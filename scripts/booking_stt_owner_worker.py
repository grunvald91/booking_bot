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

ALTERNATIVES=("openai/whisper-large-v3-turbo","microsoft/mai-transcribe-2.5","openai/gpt-4o-mini-transcribe")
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

async def main():
    s=get_settings()
    if not isinstance(get_stt(s),OpenAICompatibleSTT) or urlsplit(s.voice_stt_base_url).hostname!="openrouter.ai":
        raise RuntimeError("unexpected provider")
    if not re.fullmatch(r"[a-zA-Z0-9._/-]{1,100}",s.voice_stt_model):
        raise RuntimeError("invalid active model")
    models=list(dict.fromkeys((s.voice_stt_model,*ALTERNATIVES)))
    samples=json.loads(sys.stdin.buffer.read(6_000_001))
    if [x["id"] for x in samples]!=["sample_1","sample_2","sample_3"]:
        raise RuntimeError("invalid sample list")
    cases=[]
    for sample in samples:
        if not 1000<=sample["duration_ms"]<=12000 or [x["name"] for x in sample["variants"]]!=list(VARIANTS):
            raise RuntimeError("invalid variants")
        for v in sample["variants"]:
            data=base64.b64decode(v["audio"],validate=True)
            if v["format"]!=("webm" if v["name"]=="gain_webm" else "wav") or not 1200<len(data)<=512000 or hashlib.sha256(data).hexdigest()!=v["sha256"]:
                raise RuntimeError("sample integrity")
            cases.append((sample["id"],v["name"],v["format"],data))
    print("owner_stt_config="+json.dumps({"active":s.voice_stt_model,"models":models,"samples":len(samples),
           "variants":list(VARIANTS),"cases":len(cases)*len(models),"max_http_requests":len(cases)*len(models)*2,
           "sha256_verified":True,"human_reference_available":False}),flush=True)
    outputs={}
    total=0
    for model in models:
        provider=BoundedSTT(api_key=s.openrouter_api_key,model=model,base_url=s.voice_stt_base_url,
                            proxy_url=s.whiteboard_proxy_url,timeout_seconds=25)
        stats={v:{"success":0,"errors":0,"empty":0,"ms":0,"cost":0.0,"priced":0} for v in VARIANTS}
        for sid,variant,fmt,data in cases:
            provider.statuses=[]
            start=time.monotonic()
            item={"model":model,"sample":sid,"variant":variant}
            st=stats[variant]
            try:
                tr=await asyncio.wait_for(provider.transcribe(data,filename="sample."+fmt,
                     content_type="audio/"+fmt,language="ru"),timeout=55)
                raw=tokens(tr.text)
                filtered=tokens(speech_text(tr))
                outputs[model,sid,variant]=filtered
                item.update(words=len(filtered),raw_words=len(raw),filter_removed_words=max(0,len(raw)-len(filtered)),
                            empty=not filtered,cost_usd=tr.cost_usd)
                st["success"]+=1;st["empty"]+=int(not filtered)
                st["ms"]+=round((time.monotonic()-start)*1000)
                if tr.cost_usd is not None:
                    st["priced"]+=1;st["cost"]+=tr.cost_usd
            except Exception as exc:
                st["errors"]+=1;item["error_type"]=type(exc).__name__
            total+=len(provider.statuses)
            item.update(elapsed_ms=round((time.monotonic()-start)*1000),http_statuses=provider.statuses)
            print("owner_stt_case="+json.dumps(item),flush=True)
        for variant,st in stats.items():
            print("owner_stt_summary="+json.dumps({"model":model,"variant":variant,
                 "success":st["success"],"errors":st["errors"],"empty":st["empty"],
                 "mean_success_ms":round(st["ms"]/st["success"]) if st["success"] else None,
                 "reported_cost_usd":round(st["cost"],8) if st["priced"] else None,"priced_cases":st["priced"]}),flush=True)
    # Agreement is a diagnostic only, never accuracy or WER. No words are persisted.
    for model in models:
        for sid in ("sample_1","sample_2","sample_3"):
            raw=outputs.get((model,sid,"raw_wav"))
            gain=outputs.get((model,sid,"gain_wav"))
            webm=outputs.get((model,sid,"gain_webm"))
            peers=[agreement(gain,outputs.get((other,sid,"gain_wav"))) for other in models if other!=model]
            peers=[x for x in peers if x is not None]
            print("owner_stt_consensus="+json.dumps({"model":model,"sample":sid,
                  "gain_agreement_percent":agreement(raw,gain),"codec_agreement_percent":agreement(gain,webm),
                  "other_model_mean_agreement_percent":round(sum(peers)/len(peers),2) if peers else None,
                  "other_model_comparisons":len(peers)}),flush=True)
    print("owner_stt_complete="+json.dumps({"http_responses":total,"database_writes":0,
          "runtime_config_changed":False,"transcripts_logged":False,"human_reference_available":False,
          "nonempty_results":sum(bool(v) for v in outputs.values()),"expected_results":len(cases)*len(models)}),flush=True)

if __name__=="__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        print("owner_stt_error="+type(exc).__name__,flush=True)
        raise SystemExit(1) from None
