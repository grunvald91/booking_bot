"""Guarded release of only ServGo intake files, with no business-record changes."""
from pathlib import Path
import hashlib
import json
import os
import shlex
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.deploy_business_creation_and_reminders import ROOT, WEB_SERVICE, connect, put, run, wait_web_ready

BASE = {
    "webapp/server.py": "f23e94f8d50a0518fa5249bd2bd9c9c3824b9c2a",
    "webapp/onboarding_requests.py": "fe754bdcb6dc99174179c33ac936d1e872e674ee",
    "webapp/templates/landing.html": "7ab71a1b170585aa2a87fec55975c6928f82b344",
    "webapp/templates/niche.html": "a1b3f0c67336605805ac24e566409303d6c68b7b",
    "webapp/static/js/landing.js": "d9aa61867e645b466e70a8ccd89da7180c99a305",
    "webapp/static/onboarding.html": "f09f1242996027182410a16d8ade60d121ba871f"
}
PREVIOUS_INTAKE = {
    "webapp/templates/landing.html": "35fed1b2f4f2da4343d70ca852854db429050eb3",
    "webapp/templates/niche.html": "a00bc6b9e074af519bd88a1f733b9c0b4bcd4349"
}
ADDED = ("webapp/intake_guard.py", "webapp/static/js/altcha-intake-1.5.1.js", "webapp/static/js/altcha-license.txt")
LIVE_FILES = tuple(BASE) + ADDED
PROMO_SERVICE = 'servgo-promo-web.service'
EXPECTED_WIDGET_SHA = "1ca3462e1dbf0dd59349815ad884fb2a265c632369475eb7322072fb141660ee"
LOCAL = Path(__file__).resolve().parents[1]

def git_blob(data):
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()

def target(path):
    return f"{ROOT}/{path}"

def fetch(sftp, path):
    try:
        with sftp.open(target(path), "rb") as f:
            return f.read(), sftp.stat(target(path)).st_mode & 0o777
    except FileNotFoundError:
        return None, 0o644

def q(s):
    return shlex.quote(s)

def check_live(client, new):
    # Read-only challenge GET verifies the nginx route and JSON without a test lead.
    for scope in ("lead", "onboarding"):
        url = f"https://promo.servgo.ru/api/landing/connect-request?intake=challenge&scope={scope}"
        d = json.loads(run(client, f"curl --fail --silent --max-time 10 --resolve promo.servgo.ru:443:127.0.0.1 {q(url)}"))
        if d.get("algorithm") != "SHA-256" or not all(d.get(k) for k in ("salt", "challenge", "signature", "maxnumber")):
            raise RuntimeError("HTTPS challenge response did not match")
    for path in ("/", "/hall-rental", "/static/onboarding.html", "/static/js/landing.js", "/static/js/altcha-intake-1.5.1.js"):
        url = "https://promo.servgo.ru" + path
        opts = f"curl --fail --silent --max-time 10 --resolve promo.servgo.ru:443:127.0.0.1 {q(url)}"
        if path.endswith("1.5.1.js"):
            seen = run(client, f"set -o pipefail; {opts} | sha256sum | cut -d' ' -f1")
            if seen != EXPECTED_WIDGET_SHA:
                raise RuntimeError("Public verification widget hash did not match")
        else:
            needle = "altcha-intake-1.5.1.js" if not path.endswith("landing.js") else "altcha: proof"
            # Capture full response before matching to avoid broken-pipe misclassification.
            run(client, f"set -e; body=$({opts}); grep -Fq {q(needle)} <<< \"$body\"")
    print("https_challenges=2 widget_and_forms=verified")

MAIL_PROBE = r'''
import os, sys, smtplib
from pathlib import Path
pid=sys.argv[1]
env=dict(x.split(b"=", 1) for x in Path("/proc", pid, "environ").read_bytes().split(b"\0") if b"=" in x)
os.environ.update({os.fsdecode(k):os.fsdecode(v) for k,v in env.items()})
import bot.config
expected="grunvaldlab@gmail.com"
landing=os.getenv("LANDING_REQUEST_EMAIL") or expected
onboarding=os.getenv("ONBOARDING_NOTIFY_EMAIL") or landing
if landing != expected or onboarding != expected:
    print("recipient_match=no")
    sys.exit(5)
print("recipient_match=yes both_forms=business_gmail")
host=os.getenv("LANDING_SMTP_HOST") or os.getenv("SMTP_HOST")
port=int(os.getenv("LANDING_SMTP_PORT") or os.getenv("SMTP_PORT") or "587")
username=os.getenv("LANDING_SMTP_USER") or os.getenv("SMTP_USER")
password=os.getenv("LANDING_SMTP_PASSWORD") or os.getenv("SMTP_PASSWORD")
ssl=(os.getenv("LANDING_SMTP_SSL") or os.getenv("SMTP_SSL") or "").lower() in {"1","true","yes"}
tls=(os.getenv("LANDING_SMTP_TLS") or os.getenv("SMTP_TLS") or "true").lower() not in {"0","false","no"}
sender=os.getenv("LANDING_SMTP_FROM") or os.getenv("SMTP_FROM") or username or expected
if host:
    try:
        with (smtplib.SMTP_SSL if ssl else smtplib.SMTP)(host,port,timeout=12) as smtp:
            smtp.ehlo()
            if tls and not ssl:
                smtp.starttls(); smtp.ehlo()
            if username and password:
                smtp.login(username,password)
            code,_=smtp.mail(sender)
            if code==250:
                code,_=smtp.rcpt(expected)
                print("smtp_gmail_rcpt="+str(code))
                smtp.rset()
            else:
                print("smtp_sender_status="+str(code))
    except Exception as exc:
        print("smtp_dry_probe="+type(exc).__name__)
else:
    print("smtp_not_configured")
'''

def live_mail(client):
    cmd = f"cd {q(ROOT)}; pid=$(systemctl show -p MainPID --value {q(WEB_SERVICE)}); ./venv/bin/python -B -c {q(MAIL_PROBE)} \"$pid\""
    print(run(client, cmd, timeout=30))

def main():
    new = {p: (LOCAL / p).read_bytes() for p in LIVE_FILES}
    if hashlib.sha256(new[ADDED[1]]).hexdigest() != EXPECTED_WIDGET_SHA:
        raise RuntimeError("Pinned verification widget hash did not match")
    password = os.environ.get("SERVGO_PASSWORD")
    if not password:
        raise RuntimeError("Production SSH credential unavailable")
    apply = os.environ.get("APPLY") == "true"
    client = connect(password)
    sftp = client.open_sftp()
    backups = {}
    touched = []
    try:
        location = run(client, f"pid=$(systemctl show -p MainPID --value {q(WEB_SERVICE)}); test \"$pid\" -gt 1; readlink -f /proc/$pid/cwd")
        if location != ROOT:
            raise RuntimeError("Production checkout is not the expected target")
        promo_cwd = run(client, f"systemctl is-active --quiet {q(PROMO_SERVICE)} && systemctl show -p WorkingDirectory --value {q(PROMO_SERVICE)}")
        if promo_cwd != ROOT:
            raise RuntimeError("Promo checkout is not the expected target")
        current = {p: fetch(sftp, p) for p in LIVE_FILES}
        drift = []
        for p,(body,mode) in current.items():
            present = git_blob(body) if body is not None else "absent"
            if body != new[p] and present not in {BASE.get(p,"absent"), PREVIOUS_INTAKE.get(p)}:
                drift.append(p)
                print(f"baseline_mismatch {p} {present}")
        if drift:
            raise RuntimeError("Refusing to overwrite production files that differ from reviewed baseline")
        print("preflight=passed baseline_files=verified")
        if not apply:
            live_mail(client)
            return
        stamp = str(int(time.time()))
        for p,(body,mode) in current.items():
            if body == new[p]:
                continue
            if body is not None:
                backup = target(p) + ".bak.intake." + stamp
                run(client, "cp -p " + q(target(p)) + " " + q(backup))
                backups[p] = backup
            put(sftp, target(p), new[p], mode)
            touched.append(p)
        if touched:
            run(client, f"cd {q(ROOT)} && ./venv/bin/python -m py_compile webapp/intake_guard.py webapp/server.py webapp/onboarding_requests.py")
            run(client, "systemctl restart " + q(WEB_SERVICE) + " " + q(PROMO_SERVICE), timeout=100)
        wait_web_ready(client)
        for attempt in range(10):
            try:
                check_live(client, new)
                break
            except (ValueError, RuntimeError):
                if attempt == 9:
                    raise
                time.sleep(2)
        live_mail(client)
        print("release=verified")
    except Exception:
        if touched:
            for p in reversed(touched):
                if p in backups:
                    run(client, "cp -p " + q(backups[p]) + " " + q(target(p)))
                else:
                    sftp.remove(target(p))
            run(client, "systemctl restart " + q(WEB_SERVICE) + " " + q(PROMO_SERVICE), timeout=100)
            wait_web_ready(client)
            print("rollback=verified")
        raise
    finally:
        sftp.close()
        client.close()


if __name__ == "__main__":
    main()
