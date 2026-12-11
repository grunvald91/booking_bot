"""Synthetic-only STT benchmark, no database writes or runtime configuration changes."""
import asyncio
import base64
import json
import re
import sys
import time
from urllib.parse import urlsplit

from app.api.voice import get_stt
from app.core.config import get_settings
from app.voice.silence import speech_text
from app.voice.stt import OpenAICompatibleSTT

# Same phrases/audio bytes across all candidates. Nothing from a real customer.
CASES = (
    ("catalogue", "Покажи список услуг"),
    ("create", "Запиши Анну Иванову завтра на стрижку в пятнадцать тридцать"),
    ("correction", "Нет не отменяй запись перенеси на шестнадцать сорок пять"),
)
ALTERNATIVES = ("openai/whisper-large-v3-turbo", "microsoft/mai-transcribe-2.5", "openai/gpt-4o-mini-transcribe")

def normalize(text):
    text = text.casefold().replace("ё","е")
    for a,b in (("15:30","пятнадцать тридцать"),("16:45","шестнадцать сорок пять")):
        text=text.replace(a,b)
    return re.findall(r"[\w]+",text)

def distance(a,b):
    row=list(range(len(b)+1))
    for i,x in enumerate(a,1):
        next_row=[i]
        for j,y in enumerate(b,1):
            next_row.append(min(next_row[-1]+1,row[j]+1,row[j-1]+(x!=y)))
        row=next_row
    return row[-1]

class BoundedSTT(OpenAICompatibleSTT):
    # Same multipart protocol and format fallback as production, but no retries
    # on transient errors: at most two HTTP requests per sample.
    async def _post_with_retries(self, client, headers, data, audio, filename, content_type):
        response=await client.post("audio/transcriptions",headers=headers,data=data,
                                   files={"file":(filename,audio,content_type)})
        self.statuses.append(response.status_code)
        return response

async def main():
    s=get_settings()
    active=get_stt(s)
    if active is None or not isinstance(active,OpenAICompatibleSTT):
        raise RuntimeError("active_adapter_unavailable")
    if urlsplit(s.voice_stt_base_url).hostname!="openrouter.ai":
        raise RuntimeError("unexpected_provider_no_alternative_requests")
    if not re.fullmatch(r"[a-zA-Z0-9._/-]{1,100}",s.voice_stt_model):
        raise RuntimeError("invalid_active_model_id")
    models=list(dict.fromkeys((s.voice_stt_model,*ALTERNATIVES)))
    samples=json.load(sys.stdin)
    if len(samples)!=len(CASES):
        raise RuntimeError("wrong_sample_count")
    audio=[]
    for item,(label,phrase) in zip(samples,CASES):
        data=base64.b64decode(item["audio"],validate=True)
        if item["id"]!=label or not 1200<len(data)<=512000 or not 300<=item["duration_ms"]<=12000:
            raise RuntimeError("invalid_sample")
        fmt=item["format"]
        if fmt not in ("wav","webm"):
            raise RuntimeError("invalid_format")
        audio.append((label,phrase,data,fmt))
    print("stt_benchmark_config="+json.dumps({"active":s.voice_stt_model,"provider":"openrouter","models":models,
           "synthetic_cases":len(audio),"max_http_requests":len(models)*len(audio)*2}),flush=True)
    total_http=0
    results=[]
    for model in models:
        provider=BoundedSTT(api_key=s.openrouter_api_key,model=model,base_url=s.voice_stt_base_url,
                            proxy_url=s.whiteboard_proxy_url,timeout_seconds=25)
        errors=0
        edits=0
        words=0
        exact=0
        critical=0
        latencies=[]
        cost=0.0
        priced=0
        for label,phrase,data,fmt in audio:
            provider.statuses=[]
            start=time.monotonic()
            ref=normalize(phrase)
            item={"model":model,"case":label,"format":fmt}
            try:
                tr=await asyncio.wait_for(provider.transcribe(data,filename="sample."+fmt,
                      content_type="audio/"+fmt,language="ru"),timeout=55)
                filtered=normalize(speech_text(tr))
                raw=normalize(tr.text)
                n=distance(ref,filtered)
                e=filtered==ref
                # Critical slots must survive even if punctuation/grammar differs.
                required={"catalogue":("список","услуг"),
                          "create":("анну","иванову","завтра","стрижку","пятнадцать","тридцать"),
                          "correction":("не","отменяй","перенеси","шестнадцать","сорок","пять")}[label]
                ok=all(x in filtered for x in required)
                item.update(raw_edits=distance(ref,raw),filtered_edits=n,reference_words=len(ref),
                            exact=e,critical_tokens_present=ok,filtered_empty=not filtered,
                            segment_count=len(tr.segments),cost_usd=tr.cost_usd)
                words+=len(ref);edits+=n;exact+=int(e);critical+=int(ok)
                if tr.cost_usd is not None:
                    priced+=1;cost+=tr.cost_usd
                latencies.append(round((time.monotonic()-start)*1000))
            except Exception as exc:
                errors+=1
                item["error_type"]=type(exc).__name__
            item.update(elapsed_ms=round((time.monotonic()-start)*1000),http_statuses=provider.statuses)
            total_http+=len(provider.statuses)
            print("stt_case="+json.dumps(item),flush=True)
        summary={"model":model,"exact":exact,"critical_tokens_present":critical,"cases":len(audio),
                 "errors":errors,"wer_percent":round(100*edits/words,2) if words else None,
                 "mean_success_ms":round(sum(latencies)/len(latencies)) if latencies else None,
                 "reported_cost_usd":round(cost,8) if priced else None,"priced_cases":priced}
        results.append(summary)
        print("stt_model_summary="+json.dumps(summary),flush=True)
    print("stt_benchmark_complete="+json.dumps({"http_responses":total_http,"database_writes":0,
          "runtime_config_changed":False,"models":len(results)}),flush=True)

if __name__=="__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        # Never output traceback, secrets, provider response text or real data.
        print("stt_benchmark_error="+type(exc).__name__,flush=True)
        raise SystemExit(1) from None
