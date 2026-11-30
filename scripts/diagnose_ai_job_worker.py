"""Read-only worker proxy preflight. Never print proxy URLs, tokens or Docker environment."""
import os
import json
import shlex
import paramiko

REMOTE = r"""
import json, os, subprocess, sys
from urllib.parse import urlsplit

container='ai-job-research-worker'
provided=sys.stdin.read().strip()
def report(**fields):
    print(json.dumps(fields), flush=True)
def docker(*args, **kwargs):
    return subprocess.run(['docker', *args], capture_output=True, text=True, timeout=45, **kwargs)
try:
    inspected=docker('inspect',container)
    if inspected.returncode:
        report(worker='not_found');sys.exit(0)
    info=json.loads(inspected.stdout)[0]
    env=dict(item.split('=',1) for item in info['Config'].get('Env',[]) if '=' in item)
    if not info['State']['Running']:
        report(worker='stopped');sys.exit(0)
    version=docker('exec',container,'node','--version')
    version_text=version.stdout.strip()
    if version.returncode or not __import__('re').fullmatch(r'v\d+\.\d+\.\d+',version_text):
        report(worker='running',node='unavailable');sys.exit(0)
    major,minor,*_=map(int,version_text[1:].split('.'))
    proxy=provided or env.get('TELEGRAM_CLI_PROXY','')
    report(worker='running',node=version_text,proxy_configured=bool(proxy),
           proxy_source='deployment_secret' if provided else 'worker_env' if proxy else 'none',
           native_proxy_supported=(major==22 and minor>=21) or major>=24)
    if not proxy:
        report(probe='blocked',reason='authorized_proxy_configuration_missing');sys.exit(0)
    try:
        parsed=urlsplit(proxy)
        if parsed.scheme not in ('http','https') or not parsed.hostname or parsed.path not in ('','/') or parsed.query or parsed.fragment:
            raise ValueError()
    except ValueError:
        report(probe='blocked',reason='invalid_proxy_configuration');sys.exit(0)
    if not ((major==22 and minor>=21) or major>=24):
        report(probe='blocked',reason='node_upgrade_required');sys.exit(0)
    # The proxy URL is delivered via stdin, never argv or console output.
    # Only these fixed Telegram origins are requested. TLS checks stay enabled.
    node_script=r'''
const fs=require('node:fs'),{spawnSync}=require('node:child_process');
const proxy=fs.readFileSync(0,'utf8').trim();
const env={...process.env,NODE_USE_ENV_PROXY:'1',HTTP_PROXY:proxy,HTTPS_PROXY:proxy,http_proxy:proxy,https_proxy:proxy,NO_PROXY:'localhost,127.0.0.1,::1',no_proxy:'localhost,127.0.0.1,::1'};
delete env.NODE_TLS_REJECT_UNAUTHORIZED;
const child=spawnSync(process.execPath,['-e',`(async()=>{for(const host of ['cloud.telegram.org','api.telegram.org']){try{const r=await fetch('https://'+host+'/',{redirect:'manual',signal:AbortSignal.timeout(10000)});console.log(JSON.stringify({host,status:r.status,reachable:r.status!==407}));}catch(e){console.log(JSON.stringify({host,reachable:false,reason:'connection_failed'}));}}})()`],{env,encoding:'utf8',timeout:25000});
for(const line of (child.stdout||'').split('\n')){try{const v=JSON.parse(line);if(['cloud.telegram.org','api.telegram.org'].includes(v.host))console.log(JSON.stringify({host:v.host,status:Number.isInteger(v.status)?v.status:null,reachable:v.reachable===true}));}catch{}}
if(child.status!==0)console.log(JSON.stringify({probe:'failed',reason:'child_failed'}));
'''
    result=docker('exec','-i',container,'node','-e',node_script,input=proxy)
    for line in result.stdout.splitlines():
        try:
            item=json.loads(line)
            if item.get('host') in ('cloud.telegram.org','api.telegram.org'):
                report(host=item['host'],reachable=item.get('reachable') is True,status=item.get('status') if isinstance(item.get('status'),int) else None)
            elif item.get('probe')=='failed':
                report(probe='failed',reason='child_failed')
        except (ValueError,TypeError):
            pass
    if result.returncode:
        report(probe='failed',reason='container_exec_failed')
except Exception:
    report(probe='failed',reason='host_preflight_failed')
    sys.exit(1)
"""
client=paramiko.SSHClient()
client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
try:
    client.connect('155.212.162.47',username='root',password=os.environ['SERVGO_PASSWORD'],timeout=20)
    stdin,stdout,stderr=client.exec_command('python3 -c '+shlex.quote(REMOTE),timeout=70)
    stdin.write(os.environ.get('AI_JOB_TELEGRAM_CLI_PROXY',''))
    stdin.channel.shutdown_write()
    # Remote program emits only a fixed, sanitized schema; never relay stderr.
    for line in stdout:
        try:
            entry=json.loads(line)
            print(json.dumps(entry))
        except ValueError:
            pass
    status=stdout.channel.recv_exit_status()
    if status:
        raise SystemExit(status)
finally:
    client.close()
