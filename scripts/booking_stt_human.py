"""Public human-read Russian FLEURS test split; CC BY 4.0, Conneau et al. 2022.
Source: https://huggingface.co/datasets/google/fleurs
Paper: https://arxiv.org/abs/2205.12446
No user/customer recordings. Same utterances in WAV and WebM, no provider credentials
leave the production host. No audio or recognized text is logged or stored as artifacts.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import urllib.parse
import urllib.request
import wave
from scripts.deploy_business_creation_and_reminders import connect

DATASET="google/fleurs"
URL="https://datasets-server.huggingface.co/rows?"+urllib.parse.urlencode(
    {"dataset":DATASET,"config":"ru_ru","split":"test","offset":0,"length":40})

def download(url, limit):
    if urllib.parse.urlsplit(url).scheme!="https":
        raise RuntimeError("non HTTPS source")
    with urllib.request.urlopen(url,timeout=40) as resp:
        if urllib.parse.urlsplit(resp.geturl()).scheme!="https":
            raise RuntimeError("non HTTPS redirect")
        data=resp.read(limit+1)
    if len(data)>limit:
        raise RuntimeError("source exceeds limit")
    return data

def decode(source,dest):
    subprocess.run(["ffmpeg","-v","error","-nostdin","-y","-i",str(source),"-ar","16000","-ac","1","-c:a","pcm_s16le",str(dest)],
                   check=True,timeout=25)

def pcm(path):
    with wave.open(str(path),"rb") as wav:
        if (wav.getframerate(),wav.getnchannels(),wav.getsampwidth())!=(16000,1,2):
            raise RuntimeError("invalid PCM")
        n=wav.getnframes()
        data=wav.readframes(n)
    return n,data

def main():
    dataset=json.loads(download(URL,4_000_000))
    rows=dataset.get("rows",[])
    selected=[]
    seen_gender=set()
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        for rec in rows:
            row=rec.get("row",{})
            gender=row.get("gender")
            text=row.get("transcription")
            clips=row.get("audio")
            n=row.get("num_samples")
            # At most eight candidates downloaded. Choose two different
            # recorded gender labels and distinct reference sentences.
            if gender not in (0,1) or gender in seen_gender or not isinstance(text,str) or not 6<=len(text.split())<=30:
                continue
            if not isinstance(n,int) or not 40000<=n<=192000 or not isinstance(clips,list) or not clips:
                continue
            if any(text==x["reference"] for x in selected):
                continue
            src=clips[0].get("src","")
            if not src.startswith("https://"):
                continue
            original=root/"original"
            original.write_bytes(download(src,6_000_000))
            wav=root/"sample.wav"
            webm=root/"sample.webm"
            decoded=root/"decoded.wav"
            decode(original,wav)
            frames,raw=pcm(wav)
            ms=round(frames/16)
            if not 2500<=ms<=12000 or not raw or len(raw)>384000:
                continue
            subprocess.run(["ffmpeg","-v","error","-nostdin","-y","-i",str(wav),"-c:a","libopus","-b:a","48k",str(webm)],check=True,timeout=25)
            decode(webm,decoded)
            frames2,_=pcm(decoded)
            if abs(frames-frames2)>160:
                raise RuntimeError("WebM duration mismatch")
            row_id=int(rec["row_idx"])
            variants=[]
            for fmt,path in (("wav",wav),("webm",webm)):
                data=path.read_bytes()
                if not 1200<len(data)<=512000:
                    raise RuntimeError("audio size")
                variants.append({"format":fmt,"sha256":hashlib.sha256(data).hexdigest(),
                    "audio":base64.b64encode(data).decode("ascii")})
            selected.append({"row":row_id,"reference":text,"duration_ms":ms,"variants":variants})
            seen_gender.add(gender)
            print("human_sample="+json.dumps({"dataset":DATASET,"config":"ru_ru","split":"test",
                    "row":row_id,"duration_ms":ms,"words":len(text.split()),"formats":["wav","webm"]}),flush=True)
            if len(selected)==2:
                break
    if len(selected)!=2:
        raise RuntimeError("two suitable public samples not available; no paid calls made")
    source=Path(__file__).with_name("booking_stt_human_worker.py").read_text()
    compile(source,"worker.py","exec")
    with connect(os.environ.get("SERVGO_PASSWORD","")) as ssh:
        stdin,stdout,_=ssh.exec_command("docker exec -i ai-growth-os-api-1 python -c "+shlex.quote(source),timeout=1000)
        stdin.write(json.dumps(selected).encode())
        stdin.flush()
        stdin.channel.shutdown_write()
        for line in stdout:
            if line.startswith(("human_stt_config=","human_stt_case=","human_stt_summary=","human_stt_complete=","human_stt_error=")):
                print(line.rstrip(),flush=True)
        if stdout.channel.recv_exit_status():
            raise SystemExit("Human STT benchmark failed")
if __name__=="__main__":
    main()
