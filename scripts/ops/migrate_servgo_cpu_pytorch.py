import csv
import fcntl
from importlib.metadata import distributions
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time
from urllib.request import urlopen

CONCIERGE = Path('/opt/sochi-concierge')
HEALTH = 'http://127.0.0.1:8090/api/health'
SPECS = {
    'concierge': (CONCIERGE / 'venv/bin/python', '2.11.0', 'sochi-concierge.service'),
    'system': (Path('/usr/bin/python3'), '2.12.0', 'sochi-concierge-web.service'),
}
PACKAGE_NAMES = {'torch', 'functorch', 'torchgen', 'triton', 'triton_kernels', 'nvidia', 'cuda'}
SMOKE = '''
from pathlib import Path
import sys
import torch
from sentence_transformers import SentenceTransformer, models
assert torch.__version__ == sys.argv[1]
assert torch.version.cuda is None
assert Path(torch.__file__).resolve().is_relative_to(Path(sys.argv[2]).resolve())
model = SentenceTransformer(modules=[models.BoW(['servgo', 'sochi'])], device='cpu')
result = model.encode(['servgo sochi', 'sochi'], convert_to_tensor=True)
assert result.device.type == 'cpu' and tuple(result.shape) == (2, 2)
assert torch.equal(result.sum(dim=1), torch.tensor([2., 1.]))
print('cpu_embedding_smoke=passed')
'''


def run(command, *, timeout=60, capture=False, env=None, check=True):
    return subprocess.run(command, timeout=timeout, text=True, capture_output=capture,
                          env=env, check=check)


def normalize(name):
    return re.sub(r'[-_.]+', '-', name.lower())


def owns_cuda_packages(name):
    return name in {'torch', 'triton', 'cuda-bindings', 'cuda-pathfinder', 'cuda-toolkit'} or name.startswith('nvidia-')


def packages_at(site):
    return {normalize(d.metadata['Name']): d for d in distributions(path=[str(site)])
            if d.metadata.get('Name')}


def free_bytes():
    stats = os.statvfs('/')
    return stats.f_bavail * stats.f_frsize


def lexists(path):
    return os.path.lexists(path)


def systemctl(*args, capture=False, check=True):
    return run(['systemctl', *args], timeout=45, capture=capture, check=check)


def check_web():
    with urlopen(HEALTH, timeout=5) as response:
        if response.status != 200:
            raise RuntimeError('Concierge web health is unavailable')


def verify_service(unit):
    last_error = None
    previous_pid = None
    for _ in range(10):
        try:
            systemctl('is-active', '--quiet', unit)
            pid = systemctl('show', '--value', '--property=MainPID', unit, capture=True).stdout.strip()
            if not pid.isdecimal() or int(pid) == 0:
                raise RuntimeError('Concierge service has no main process')
            check_web()
            if previous_pid == pid:
                print(f'verified_service={unit} stable_pid={pid} web_health=200', flush=True)
                return
            previous_pid = pid
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            previous_pid, last_error = None, exc
        time.sleep(2)
    raise RuntimeError('Concierge failed the post-restart service check') from last_error


def environment_paths(python):
    code = ('import json; from pip._internal.locations import get_scheme; '
            's=get_scheme("torch"); print(json.dumps([s.purelib,s.scripts]))')
    out = run([python, '-I', '-c', code], capture=True)
    return tuple(Path(value) for value in json.loads(out.stdout))


def requirements_check(python):
    result = run([python, '-I', '-m', 'pip', '--isolated', 'check'], capture=True, check=False)
    if result.returncode not in {0, 1} or (result.returncode and not result.stdout.strip()):
        raise RuntimeError('Could not verify Python requirements')
    return set(result.stdout.splitlines()) if result.returncode else set()


def verify_external_dependencies(packages, targets):
    from pip._vendor.packaging.requirements import Requirement

    removals = targets - {'torch'}
    for name, dist in packages.items():
        if name in targets:
            continue
        for line in dist.requires or []:
            req = Requirement(line)
            if normalize(req.name) in removals and (req.marker is None or req.marker.evaluate({'extra': ''})):
                raise RuntimeError(f'{name} requires {normalize(req.name)} outside the PyTorch stack')


def owned_paths(packages, targets, site, scripts):
    paths = set()
    for name in sorted(targets):
        dist = packages[name]
        if not dist.files:
            raise RuntimeError(f'No installed file manifest for {name}')
        for entry in dist.files:
            path = Path(os.path.normpath(dist.locate_file(entry)))
            if not lexists(path):
                continue
            if path.is_relative_to(site):
                top = path.relative_to(site).parts[0]
                dist_name = normalize(top.removesuffix('.dist-info').rsplit('-', 1)[0])
                allowed = (top in PACKAGE_NAMES or top.startswith(('cuda_', 'cuda-')) or
                           (top.endswith('.dist-info') and dist_name in targets))
                if not allowed:
                    raise RuntimeError(f'Unexpected top-level path for {name}: {top}')
                paths.add(site / top)
            elif path.parent == scripts and path.is_file():
                paths.add(path)
            else:
                raise RuntimeError(f'Unexpected path outside Python install roots for {name}: {path.name}')
    for name in packages.keys() - targets:
        dist = packages[name]
        for entry in dist.files or []:
            path = Path(os.path.normpath(dist.locate_file(entry)))
            top = site / path.relative_to(site).parts[0] if path.is_relative_to(site) else path
            if top in paths and lexists(path):
                raise RuntimeError(f'{name} shares a path with the packages being replaced: {top.name}')
    return paths


def stage_wheel(python, wheel, stage, site, scripts):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
    run([python, '-I', '-m', 'pip', '--isolated', 'install', '--no-index', '--no-deps',
         '--no-cache-dir', '--no-compile', '--target', stage, wheel], timeout=180, env=env)
    staged_dist = packages_at(stage)
    if set(staged_dist) != {'torch'}:
        raise RuntimeError('The staged wheel contains unexpected Python distributions')
    plan = {}
    for path in stage.iterdir():
        if path.name == 'bin' and path.is_dir():
            for entry in path.iterdir():
                if not entry.is_file():
                    raise RuntimeError('The wheel contains an unexpected script entry')
                plan[entry] = scripts / entry.name
        else:
            if path.name not in PACKAGE_NAMES and not re.fullmatch(r'torch-[^/]+\.dist-info', path.name):
                raise RuntimeError(f'The wheel contains an unexpected path: {path.name}')
            plan[path] = site / path.name
    record = next(stage.glob('torch-*.dist-info/RECORD'))
    with record.open(newline='') as file:
        rows = list(csv.reader(file))
    relocated = {source.name: os.path.relpath(target, site) for source, target in plan.items()
                 if source.parent == stage / 'bin'}
    for row in rows:
        entry = Path(row[0])
        if '..' in entry.parts and entry.name in relocated:
            row[0] = relocated[entry.name]
    with record.open('w', newline='') as file:
        csv.writer(file).writerows(rows)
    return plan


def smoke(python, version, site, staged=False):
    env = dict(os.environ, HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', PYTHONDONTWRITEBYTECODE='1',
               OMP_NUM_THREADS='1', MKL_NUM_THREADS='1')
    if staged:
        env['PYTHONPATH'] = str(site)
    else:
        env.pop('PYTHONPATH', None)
    run([python, '-B', '-s', '-c', SMOKE, version, site], timeout=50, env=env)


def reject_live_maps(site):
    for entry in Path('/proc').iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            data = (entry / 'maps').read_text(errors='replace')
        except OSError:
            continue
        if any(f'{site}/{name}/' in data for name in PACKAGE_NAMES):
            raise RuntimeError(f'Python native modules are still mapped in process {entry.name}')


def migrate(work, stage_name):
    python, original_version, unit = SPECS[stage_name]
    version = original_version + '+cpu'
    site, scripts = environment_paths(python)
    if stage_name == 'system':
        if not site.is_relative_to('/usr/local/lib') or scripts != Path('/usr/local/bin'):
            raise RuntimeError('Unexpected system Python installation roots')
        concierge_purelib, _ = environment_paths(SPECS['concierge'][0])
        if packages_at(concierge_purelib)['torch'].version != '2.11.0+cpu':
            raise RuntimeError('Concierge venv has not passed the first stage')
    elif not all(path.is_relative_to(CONCIERGE / 'venv') for path in (site, scripts)):
        raise RuntimeError('Unexpected Concierge Python installation roots')

    packages = packages_at(site)
    if packages['torch'].version == version and not any(name.startswith('nvidia-') for name in packages):
        smoke(python, version, site)
        verify_service(unit)
        print(f'stage={stage_name} already_migrated=yes')
        return
    if packages['torch'].version != original_version:
        raise RuntimeError('Installed PyTorch version changed since the audit')

    if os.stat(work).st_dev != os.stat(site).st_dev or os.stat(work).st_dev != os.stat(scripts).st_dev:
        raise RuntimeError('The temporary and installation paths must use the same filesystem')
    if free_bytes() < 1400 * 1024**2:
        raise RuntimeError('Insufficient free space to safely stage the CPU wheel')
    targets = {name for name in packages if owns_cuda_packages(name)}
    verify_external_dependencies(packages, targets)
    old_paths = owned_paths(packages, targets, site, scripts)
    before_errors = requirements_check(python)
    verify_service(unit)
    if stage_name == 'concierge' and systemctl('is-active', '--quiet', 'sochi-weekly-plan.service', check=False).returncode == 0:
        raise RuntimeError('The weekly planning task is currently running')
    wheel, = work.glob('torch-*.whl')
    staged = work / 'staged'
    installs = stage_wheel(python, wheel, staged, site, scripts)
    if any(lexists(path) and path not in old_paths for path in installs.values()):
        raise RuntimeError('The CPU wheel would overwrite a path from another package')
    smoke(python, version, staged, staged=True)
    print(f'stage={stage_name} target_distributions={len(targets)} old_paths={len(old_paths)}', flush=True)

    backup = work / 'backup'
    backup.mkdir()
    guard = work / 'rollback-in-progress'
    moved = []
    installed = []
    guard.touch()
    try:
        systemctl('stop', unit)
        reject_live_maps(site)
        for index, path in enumerate(sorted(old_paths)):
            saved = backup / str(index)
            moved.append((path, saved))
            with (backup / 'restore.jsonl').open('a') as log:
                log.write(json.dumps([str(path), str(saved)]) + '\n')
            path.rename(saved)
        for source, target in installs.items():
            installed.append((source, target))
            source.rename(target)
        smoke(python, version, site)
        if any(owns_cuda_packages(name) and name != 'torch' for name in packages_at(site)):
            raise RuntimeError('CUDA-only packages remained in the switched environment')
        if requirements_check(python) - before_errors:
            raise RuntimeError('The switch introduced new pip dependency errors')
        systemctl('start', unit)
        verify_service(unit)
    except BaseException:
        print('rollback=starting', flush=True)
        systemctl('stop', unit, check=False)
        for source, target in reversed(installed):
            if lexists(target) and not lexists(source):
                target.rename(source)
        for path, saved in reversed(moved):
            if lexists(saved):
                saved.rename(path)
        systemctl('start', unit)
        verify_service(unit)
        guard.unlink()
        print('rollback=verified', flush=True)
        raise
    shutil.rmtree(backup)
    guard.unlink()
    print(f'stage={stage_name} migrated={version} preexisting_pip_errors={len(before_errors)}', flush=True)


def interrupted(signum, _frame):
    raise InterruptedError(f'Migration interrupted by signal {signum}')


if __name__ == '__main__':
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, interrupted)
    with open('/run/lock/servgo-cpu-pytorch.lock', 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        migrate(Path(sys.argv[1]), sys.argv[2])
