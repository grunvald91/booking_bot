"""Read-only production readiness audit; never print environment values or source."""
import ast
import hashlib
import os
from pathlib import Path
import subprocess
from scripts.deploy_business_creation_and_reminders import ROOT, connect, run, WEB_SERVICE, BOT_SERVICE, wait_web_ready
from scripts.deploy_vk_id_guarded import remote_python

FILES = (
    "database/models.py", "database/database.py", "web/api/routes/notifications.py",
    "web/api/routes/mail_pwa.py", "web/api/routes/owner_mail.py",
    "web/api/routes/mail_campaign_worker.py", "web/api/routes/mail_pwa_push.py",
    "bot/services/push_binding.py", "bot/services/webpush.py", "bot/services/push_routes.py",
)
REMOTE_PROBE = """
import os, pathlib, subprocess
keys = ('DATABASE_URL','VAPID_PUBLIC_KEY','VAPID_PRIVATE_KEY','VAPID_SUBJECT',
        'SERVGO_MAIL_GATEWAY_ENABLED','SERVGO_MAIL_OWNER_USER_ID','SERVGO_MAIL_OWNER_TELEGRAM_ID',
        'STUDIO_INTERNAL_KEY')
def process_env(unit):
    pid = subprocess.check_output(['systemctl','show','-p','MainPID','--value',unit],text=True).strip()
    if not pid.isdecimal() or int(pid) < 2:
        raise RuntimeError('invalid service PID')
    return dict(x.split(b'=',1) for x in pathlib.Path('/proc/'+pid+'/environ').read_bytes().split(b'\\0') if b'=' in x)
api = process_env('booking-web-api.service')
worker = process_env('servgo-mail-worker.service')
for key in keys:
    k = key.encode()
    a, w = api.get(k,b'').strip(), worker.get(k,b'').strip()
    print('ENV '+key+' api_present='+str(bool(a)).lower()+' worker_present='+str(bool(w)).lower()+' equal='+str(bool(a and w and a==w)).lower())
for unit in ('booking-web-api.service','servgo-mail-worker.service'):
    raw = subprocess.check_output(['systemctl','show','-p','EnvironmentFiles','--value',unit],text=True)
    for token in raw.split():
        if not token.startswith('/'):
            continue
        p=pathlib.Path(token)
        try:
            st=p.lstat()
            if not p.is_file() or p.is_symlink() or st.st_uid!=0 or st.st_mode & 0o077:
                print('ENV_FILE',unit,'not_root_private')
                continue
            names=set(line.split(b'=',1)[0].strip().removeprefix(b'export ') for line in p.read_bytes().splitlines() if b'=' in line)
            print('ENV_FILE',unit,p.name,'required_keys='+','.join(k for k in keys if k.encode() in names))
        except OSError:
            print('ENV_FILE',unit,'unavailable')
print('WORKER_MAIL_GATEWAY='+str(worker.get(b'SERVGO_MAIL_GATEWAY_ENABLED',b'').lower() in (b'1',b'true',b'yes')).lower())
"""
def structure(data):
    tree = ast.parse(data)
    result = {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            result["class:"+node.name] = ast.dump(ast.Module(body=[ast.ClassDef(name=node.name, bases=node.bases, keywords=node.keywords, body=[ast.Pass()], decorator_list=node.decorator_list)], type_ignores=[]), include_attributes=False)
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    key = "method:"+item.name
                elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                    key = "field:"+item.target.id
                elif isinstance(item, ast.Assign) and len(item.targets)==1 and isinstance(item.targets[0], ast.Name):
                    key = "field:"+item.targets[0].id
                else:
                    key = "other:"+str(len(result))
                result[node.name+"."+key] = ast.dump(item, include_attributes=False)
        elif isinstance(node,(ast.Import,ast.ImportFrom)):
            key="import:"+",".join(alias.name for alias in node.names)
            result[key] = ast.dump(node,include_attributes=False)
        else:
            key="top:"+str(len(result))
            result[key]=ast.dump(node,include_attributes=False)
    return result

def summarize_model_drift(server, desired):
    a,b=structure(server),structure(desired)
    for key in sorted(a.keys() | b.keys()):
        if a.get(key)!=b.get(key):
            label="server_only" if key not in b else "repo_only" if key not in a else "different"
            print("MODEL_AST",label,key)

def main():
    client = connect(os.environ["SERVGO_PASSWORD"])
    try:
        for unit in (WEB_SERVICE, BOT_SERVICE, "servgo-mail-worker.service"):
            print("SERVICE", unit, run(client, "systemctl is-active "+unit))
        wait_web_ready(client)
        with client.open_sftp() as sftp:
            for path in FILES:
                target = Path(path)
                try:
                    with sftp.open(ROOT+"/"+path, "rb") as f:
                        data = f.read()
                except FileNotFoundError:
                    print("FILE", path, "absent")
                    continue
                blob = hashlib.sha1(f"blob {len(data)}\0".encode()+data).hexdigest()
                if target.is_file() and target.read_bytes() == data:
                    state = "current"
                else:
                    check = subprocess.run(["git","cat-file","-t",blob],capture_output=True,text=True)
                    state = "known_git_blob" if check.returncode == 0 and check.stdout.strip()=="blob" else "unrecognized"
                print("FILE", path, state, blob)
                if path == "database/models.py" and state != "current":
                    summarize_model_drift(data, target.read_bytes())
        print(remote_python(client, REMOTE_PROBE, 60))
    finally:
        client.close()
if __name__ == "__main__":
    main()
