"""Generate three known Russian samples locally, run bounded comparison in live Growth container."""
import base64
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import wave
from scripts.deploy_business_creation_and_reminders import connect

CASES=(("catalogue","Покажи список услуг","wav","ru",125),
       ("create","Запиши Анну Иванову завтра на стрижку в пятнадцать тридцать","webm","ru+f3",145),
       ("correction","Нет не отменяй запись перенеси на шестнадцать сорок пять","wav","ru",155))

def main():
    samples=[]
    with tempfile.TemporaryDirectory() as tmp:
        for label,phrase,fmt,voice,speed in CASES:
            path=Path(tmp)/"original.wav"
            padded=Path(tmp)/"padded.wav"
            subprocess.run(["espeak-ng","-v",voice,"-s",str(speed),"-w",str(path),phrase],check=True,timeout=20)
            subprocess.run(["ffmpeg","-v","error","-y","-i",str(path),"-af","adelay=250,apad=pad_dur=0.25",
                            "-ar","16000","-ac","1","-c:a","pcm_s16le",str(padded)],check=True,timeout=20)
            with wave.open(str(padded),"rb") as wav:
                ms=round(1000*wav.getnframes()/wav.getframerate())
            output=padded
            if fmt=="webm":
                output=Path(tmp)/"sample.webm"
                subprocess.run(["ffmpeg","-v","error","-y","-i",str(padded),"-c:a","libopus",
                                "-b:a","32k",str(output)],check=True,timeout=20)
            data=output.read_bytes()
            if not 1200<len(data)<=512000 or not 300<=ms<=12000:
                raise RuntimeError("sample limit")
            samples.append({"id":label,"audio":base64.b64encode(data).decode(),"duration_ms":ms,"format":fmt})
    source=Path(__file__).with_name("booking_stt_benchmark_worker.py").read_text()
    compile(source,"worker.py","exec")
    with connect(os.environ.get("SERVGO_PASSWORD","")) as ssh:
        stdin,stdout,_=ssh.exec_command("docker exec -i ai-growth-os-api-1 python -c "+shlex.quote(source),timeout=840)
        stdin.write(json.dumps(samples).encode())
        stdin.flush()
        stdin.channel.shutdown_write()
        for line in stdout:
            if line.startswith(("stt_benchmark_","stt_case=","stt_model_summary=")):
                print(line.rstrip(),flush=True)
        if stdout.channel.recv_exit_status():
            raise SystemExit("STT benchmark failed")

if __name__=="__main__":
    main()
