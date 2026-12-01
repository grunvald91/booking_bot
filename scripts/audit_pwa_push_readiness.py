"""Read-only production readiness audit; never print environment values or source."""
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
print('WORKER_MAIL_GATEWAY='+str(worker.get(b'SERVGO_MAIL_GATEWAY_ENABLED',b'').lower() in (b'1',b'true',b'yes')).lower())
"""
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
        print(remote_python(client, REMOTE_PROBE, 60))
    finally:
        client.close()
if __name__ == "__main__":
    main()
