"""Bounded public corpus evaluation in the production container, no DB writes."""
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

def normalize(text):
    return re.findall(r"[\w]+",text.casefold().replace("ё","е"))

def distance(a,b):
    row=list(range(len(b)+1))
    for i,x in enumerate(a,1):
        next_row=[i]
        for j,y in enumerate(b,1):
            next_row.append(min(next_row[-1]+1,row[j]+1,row[j-1]+(x!=y)))
        row=next_row
    return row[-1]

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
        raise RuntimeError("invalid model id")
    models=list(dict.fromkeys((s.voice_stt_model,*ALTERNATIVES)))
    samples=json.load(sys.stdin)
    if len(samples)!=2 or len({x["row"] for x in samples})!=2:
        raise RuntimeError("invalid sample count")
    audio=[]
    for sample in samples:
        ref=normalize(sample["reference"])
        if not 6<=len(ref)<=40 or not 2500<=sample["duration_ms"]<=12000:
            raise RuntimeError("invalid reference")
        variants=sample["variants"]
        if [v["format"] for v in variants]!=["wav","webm"]:
            raise RuntimeError("invalid formats")
        for v in variants:
            data=base64.b64decode(v["audio"],validate=True)
            if not 1200<len(data)<=512000 or hashlib.sha256(data).hexdigest()!=v["sha256"]:
                raise RuntimeError("transport integrity failure")
            audio.append((sample["row"],ref,v["format"],data))
    print("human_stt_config="+json.dumps({"active":s.voice_stt_model,"models":models,
           "public_utterances":len(samples),"variants":len(audio),"max_http_requests":len(models)*len(audio)*2,
           "sha256_verified":True}),flush=True)
    total=0
    for model in models:
        provider=BoundedSTT(api_key=s.openrouter_api_key,model=model,base_url=s.voice_stt_base_url,
                            proxy_url=s.whiteboard_proxy_url,timeout_seconds=25)
        stats={fmt:{"edits":0,"raw_edits":0,"words":0,"success":0,"errors":0,"exact":0,
                    "ms":0,"cost":0.0,"priced":0} for fmt in ("wav","webm")}
        for rid,ref,fmt,data in audio:
            provider.statuses=[]
            start=time.monotonic()
            item={"model":model,"row":rid,"format":fmt,"reference_words":len(ref)}
            st=stats[fmt]
            try:
                tr=await asyncio.wait_for(provider.transcribe(data,filename="sample."+fmt,
                     content_type="audio/"+fmt,language="ru"),timeout=55)
                filtered=normalize(speech_text(tr))
                raw=normalize(tr.text)
                n=distance(ref,filtered)
                raw_n=distance(ref,raw)
                item.update(raw_edits=raw_n,filtered_edits=n,exact=filtered==ref,
                            filtered_empty=not filtered,cost_usd=tr.cost_usd)
                st["words"]+=len(ref);st["edits"]+=n;st["raw_edits"]+=raw_n
                st["success"]+=1;st["exact"]+=int(filtered==ref)
                st["ms"]+=round((time.monotonic()-start)*1000)
                if tr.cost_usd is not None:
                    st["priced"]+=1;st["cost"]+=tr.cost_usd
            except Exception as exc:
                st["errors"]+=1;item["error_type"]=type(exc).__name__
            total+=len(provider.statuses)
            item.update(elapsed_ms=round((time.monotonic()-start)*1000),http_statuses=provider.statuses)
            print("human_stt_case="+json.dumps(item),flush=True)
        for fmt,st in stats.items():
            print("human_stt_summary="+json.dumps({"model":model,"format":fmt,
                "success":st["success"],"errors":st["errors"],"exact":st["exact"],
                "wer_percent":round(100*st["edits"]/st["words"],2) if st["words"] else None,
                "raw_wer_percent":round(100*st["raw_edits"]/st["words"],2) if st["words"] else None,
                "mean_success_ms":round(st["ms"]/st["success"]) if st["success"] else None,
                "reported_cost_usd":round(st["cost"],8) if st["priced"] else None,
                "priced_cases":st["priced"]}),flush=True)
    print("human_stt_complete="+json.dumps({"http_responses":total,"database_writes":0,
          "runtime_config_changed":False}),flush=True)

if __name__=="__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        print("human_stt_error="+type(exc).__name__,flush=True)
        raise SystemExit(1) from None
