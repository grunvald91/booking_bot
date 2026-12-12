"""Owner-authorized short recordings only. Compare gain and browser codec, no booking writes."""
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import shlex
import struct
import subprocess
import tempfile
import wave
from vosk import Model, KaldiRecognizer, SetLogLevel
from scripts.deploy_business_creation_and_reminders import connect

ROOT=Path(__file__).resolve().parents[1]
FIXTURES=ROOT/"tests"/"fixtures"/"owner_stt_20261212"
CLIPS=(
 ("sample_1","ebe20e6f8a31a56bbee32684ac6ea524ac67e38ebd346308e83f3f662ca3bb26"),
 ("sample_2","bcb19333ff8aaf1c577928aa4209c5f6d6922dad89b4bf665bc77e859a3560b8"),
 ("sample_3","d2db92e608af37e193c2c05342bc4f0d88470ed3d68e2f83fb955ffabc496dc7"),
)

def ff(*args):
    subprocess.run(["ffmpeg","-v","error","-nostdin","-y",*map(str,args)],check=True,timeout=30)

def stats(path):
    with wave.open(str(path),"rb") as wav:
        if (wav.getframerate(),wav.getnchannels(),wav.getsampwidth())!=(16000,1,2):
            raise RuntimeError("unexpected PCM format")
        frames=wav.getnframes()
        data=wav.readframes(frames)
    values=[v[0] for v in struct.iter_unpack("<h",data)]
    rms=math.sqrt(sum(v*v for v in values)/len(values))/32768
    peak=max(abs(v) for v in values)/32768
    return frames,20*math.log10(max(rms,1e-12)),20*math.log10(max(peak,1e-12))

def local_reference(model,path):
    words=[]
    with wave.open(str(path),"rb") as wav:
        recognizer=KaldiRecognizer(model,16000)
        recognizer.SetWords(True)
        while True:
            data=wav.readframes(4000)
            if not data:
                break
            if recognizer.AcceptWaveform(data):
                words.extend(json.loads(recognizer.Result()).get("result",[]))
        words.extend(json.loads(recognizer.FinalResult()).get("result",[]))
    return [{"word":w["word"],"conf":round(float(w.get("conf",0)),4)} for w in words]

def main():
    SetLogLevel(-1)
    model=Model(os.environ["VOSK_MODEL_PATH"])
    samples=[]
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        for sid,digest in CLIPS:
            clip=FIXTURES/(sid+".aac")
            if hashlib.sha256(clip.read_bytes()).hexdigest()!=digest:
                raise RuntimeError("fixture checksum mismatch")
            raw=root/"raw.wav"; gain=root/"gain.wav"; webm=root/"gain.webm"; decoded=root/"decoded.wav"
            ff("-i",clip,"-ar","16000","-ac","1","-c:a","pcm_s16le",raw)
            frames,rms,peak=stats(raw)
            if not 16000<=frames<=192000:
                raise RuntimeError("unexpected clip duration")
            # Aim for -22 dBFS RMS, cap gain and preserve at least 1 dB headroom.
            db=max(0,min(20,-22-rms,-1-peak))
            ff("-i",raw,"-af",f"volume={db:.4f}dB","-c:a","pcm_s16le",gain)
            n,gained_rms,gained_peak=stats(gain)
            if n!=frames or gained_peak>-0.5:
                raise RuntimeError("gain processing changed length or clipped")
            ff("-i",gain,"-c:a","libopus","-b:a","48k",webm)
            ff("-i",webm,"-ar","16000","-ac","1","-c:a","pcm_s16le",decoded)
            n2,_,_=stats(decoded)
            if abs(n2-frames)>160:
                raise RuntimeError("codec duration mismatch")
            variants=[]
            for name,fmt,path in (("raw_wav","wav",raw),("gain_wav","wav",gain),("gain_webm","webm",webm)):
                data=path.read_bytes()
                if not 1200<len(data)<=512000:
                    raise RuntimeError("audio size")
                variants.append({"name":name,"format":fmt,"sha256":hashlib.sha256(data).hexdigest(),
                     "audio":base64.b64encode(data).decode("ascii")})
            reference=local_reference(model,raw)
            gain_ref=local_reference(model,gain)
            samples.append({"id":sid,"duration_ms":round(frames/16),"variants":variants,
                            "local_raw":reference,"local_gain":gain_ref})
            print("local_reference="+json.dumps({"id":sid,"raw_words":len(reference),
                "gain_words":len(gain_ref),"raw_mean_conf":round(sum(w["conf"] for w in reference)/len(reference),3) if reference else None,
                "gain_mean_conf":round(sum(w["conf"] for w in gain_ref)/len(gain_ref),3) if gain_ref else None}),flush=True)
            print("owner_clip="+json.dumps({"id":sid,"duration_ms":round(frames/16),"raw_rms_dbfs":round(rms,2),
                 "gain_db":round(db,2),"gain_rms_dbfs":round(gained_rms,2),"peak_dbfs":round(gained_peak,2),
                 "codec_duration_verified":True}),flush=True)
        silence=root/"silence.wav"
        with wave.open(str(silence),"wb") as wav:
            wav.setnchannels(1);wav.setsampwidth(2);wav.setframerate(16000)
            wav.writeframes(b"\0"*16000*2*3)
        data=silence.read_bytes()
        samples.append({"id":"silence","duration_ms":3000,"variants":[{"name":"raw_wav","format":"wav",
                         "sha256":hashlib.sha256(data).hexdigest(),"audio":base64.b64encode(data).decode()}],
                         "local_raw":[],"local_gain":[]})
    source=Path(__file__).with_name("booking_stt_final_worker.py").read_text()
    compile(source,"worker.py","exec")
    with connect(os.environ.get("SERVGO_PASSWORD","")) as ssh:
        stdin,stdout,_=ssh.exec_command("docker exec -i ai-growth-os-api-1 python -c "+shlex.quote(source),timeout=1300)
        stdin.write(json.dumps(samples).encode())
        stdin.flush()
        stdin.channel.shutdown_write()
        for line in stdout:
            if line.startswith(("final_stt_config=","final_stt_case=","final_stt_summary=","final_stt_complete=","final_stt_error=")):
                print(line.rstrip(),flush=True)
        if stdout.channel.recv_exit_status():
            raise SystemExit("Owner voice comparison failed")

if __name__=="__main__":
    main()
