"""Bounded STT benchmark: owner-approved recordings; no transcripts logged."""
import asyncio
import base64
import hashlib
import json
import re
import sys
import time
from urllib.parse import urlsplit
from app.api.voice import get_stt
from app.core.config import get_settings
from app.voice.silence import speech_text
from app.voice.stt import OpenAICompatibleSTT

ALTERNATIVES=("openai/whisper-large-v3","openai/whisper-large-v3-turbo")
VARIANTS=("raw_wav","gain_wav","gain_webm")

def tokens(text):
    return re.findall(r"\w+",text.casefold().replace("ё","е"))

def distance(a,b):
    row=list(range(len(b)+1))
    for i,x in enumerate(a,1):
        next_row=[i]
        for j,y in enumerate(b,1):
            next_row.append(min(next_row[-1]+1,row[j]+1,row[j-1]+(x!=y)))
        row=next_row
    return row[-1]

def agreement(a,b):
    if not a or not b:
        return None
    return round(100*(1-distance(a,b)/max(len(a),len(b))),2)

class BoundedSTT(OpenAICompatibleSTT):
    async def _post_with_retries(self,client,headers,data,audio,filename,content_type):
        response=await client.post("audio/transcriptions",headers=headers,data=data,
                                  files={"file":(filename,audio,content_type)})
        self.statuses.append(response.status_code)
        return response

def reference(sample):
    a=sample["local_raw"];b=sample["local_gain"]
    for seq in (a,b):
        if not isinstance(seq,list) or len(seq)>100 or any(
            not isinstance(x.get("word"),str) or not 0<=x.get("conf",-1)<=1 for x in seq):
            raise RuntimeError("invalid local reference")
    ra=tokens(" ".join(x["word"] for x in a))
    rb=tokens(" ".join(x["word"] for x in b))
    same=agreement(ra,rb)
    confidence=sum(x["conf"] for x in a)/len(a) if a else 0
    eligible=len(ra)>=5 and same is not None and same>=65 and confidence>=0.65
    return ra if eligible else None,same,round(confidence,3)

async def main():
    from app.voice.silence import precheck_audio,is_phantom
    s=get_settings()
    if not isinstance(get_stt(s),OpenAICompatibleSTT) or urlsplit(s.voice_stt_base_url).hostname!="openrouter.ai":
        raise RuntimeError("unexpected provider")
    if s.voice_stt_model not in ALTERNATIVES:
        raise RuntimeError("active model changed")
    samples=json.loads(sys.stdin.buffer.read(6_000_001))
    if [x["id"] for x in samples]!=["sample_1","sample_2","sample_3","silence"]:
        raise RuntimeError("invalid sample list")
    cases=[]
    for sample in samples:
        sid=sample["id"]
        expected=list(VARIANTS) if sid!="silence" else ["raw_wav"]
        if not 1000<=sample["duration_ms"]<=12000 or [x["name"] for x in sample["variants"]]!=expected:
            raise RuntimeError("invalid variants")
        ref,same,conf=reference(sample)
        for v in sample["variants"]:
            data=base64.b64decode(v["audio"],validate=True)
            if v["format"]!=("webm" if v["name"]=="gain_webm" else "wav") or not 1200<len(data)<=512000 or hashlib.sha256(data).hexdigest()!=v["sha256"]:
                raise RuntimeError("sample integrity")
            if sid=="silence":
                check=precheck_audio(data,duration_ms=3000,min_audio_ms=s.voice_min_audio_ms,
                                     silence_rms=s.voice_silence_rms)
                if check.ok or check.reason!="silence":
                    raise RuntimeError("production silence precheck failed")
                print("final_stt_case="+json.dumps({"sample":"silence","production_precheck":"passed","provider_call":False}),flush=True)
            elif v["name"]=="gain_wav":
                continue
            cases.append((sid,v["name"],v["format"],data,ref,same,conf))
    print("final_stt_config="+json.dumps({"active":s.voice_stt_model,"models":ALTERNATIVES,
        "max_http_requests":len(cases)*len(ALTERNATIVES)*2,"reference":"independent_vosk_proxy_not_ground_truth",
        "sha256_verified":True}),flush=True)
    total=0
    for model in ALTERNATIVES:
        provider=BoundedSTT(api_key=s.openrouter_api_key,model=model,base_url=s.voice_stt_base_url,
                            proxy_url=s.whiteboard_proxy_url,timeout_seconds=25)
        summary={"model":model,"reference_cases":0,"reference_words":0,"reference_edits":0,
                 "speech_success":0,"errors":0,"empty":0,"silence_nonempty":None,"cost_usd":0.0,"priced":0,"ms":0}
        for sid,variant,fmt,data,ref,same,conf in cases:
            provider.statuses=[]
            start=time.monotonic()
            item={"model":model,"sample":sid,"variant":variant,"local_agreement":same,
                  "local_mean_confidence":conf,"reference_eligible":ref is not None}
            try:
                tr=await asyncio.wait_for(provider.transcribe(data,filename="sample."+fmt,
                     content_type="audio/"+fmt,language="ru"),timeout=55)
                raw=tokens(tr.text); filtered=tokens(speech_text(tr))
                item.update(words=len(filtered),raw_words=len(raw),empty=not filtered,
                            known_phantom=is_phantom(tr.text),cost_usd=tr.cost_usd)
                if sid=="silence":
                    summary["silence_nonempty"]=bool(filtered)
                else:
                    summary["speech_success"]+=1
                    summary["empty"]+=int(not filtered)
                    summary["ms"]+=round((time.monotonic()-start)*1000)
                    if ref is not None:
                        n=distance(ref,filtered)
                        item.update(reference_words=len(ref),reference_edits=n,
                                    independent_reference_disagreement_percent=round(100*n/len(ref),2))
                        summary["reference_cases"]+=1
                        summary["reference_words"]+=len(ref);summary["reference_edits"]+=n
                if tr.cost_usd is not None:
                    summary["cost_usd"]+=tr.cost_usd;summary["priced"]+=1
            except Exception as exc:
                summary["errors"]+=1
                item["error_type"]=type(exc).__name__
            total+=len(provider.statuses)
            item.update(elapsed_ms=round((time.monotonic()-start)*1000),http_statuses=provider.statuses)
            print("final_stt_case="+json.dumps(item),flush=True)
        summary["independent_reference_disagreement_percent"]=round(100*summary["reference_edits"]/summary["reference_words"],2) if summary["reference_words"] else None
        summary["mean_speech_success_ms"]=round(summary["ms"]/summary["speech_success"]) if summary["speech_success"] else None
        summary["cost_usd"]=round(summary["cost_usd"],8)
        print("final_stt_summary="+json.dumps(summary),flush=True)
    print("final_stt_complete="+json.dumps({"http_responses":total,"database_writes":0,"runtime_config_changed":False,
          "transcripts_logged":False,"human_reference_available":False}),flush=True)

if __name__=="__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        print("final_stt_error="+type(exc).__name__,flush=True)
        raise SystemExit(1) from None
