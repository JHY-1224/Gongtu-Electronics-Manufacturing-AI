"""Greedy first answers and separate teacher-forced training diagnostics. No development answer key."""
import sys, json, hashlib, time, math
from pathlib import Path
import torch, transformers, peft
from peft import PeftModel
from transformers import AutoTokenizer, AutoModelForCausalLM, GenerationConfig
from text_v14_train import model_info, read, write, inputs, text_example, digest
stage=sys.argv[1]
assert stage in ("A","B","smoke")
folder=Path(stage)
arm="B" if stage=="smoke" else stage
splits,signed,training_config=inputs(arm)
model_dir,rev,base_hash=model_info()
run=read(folder/"run.json")
assert run["config"]==training_config and run["data"]==signed["split_sha256"]
assert run["arm"]==arm and run["revision"]==rev and run["base_file_digests"]==base_hash
assert run["smoke_only"]==(stage=="smoke") and run["steps"]==(1 if stage=="smoke" else 28)
assert run["approval_sha256"]==digest(Path("text-approval.json"))
adapter=folder/"adapter"
assert {p.name:digest(p) for p in adapter.iterdir() if p.is_file()}==run["adapter_sha256"]
sha=run["adapter_sha256"]["adapter_model.safetensors"]
dev=[json.loads(s) for s in Path("probe.jsonl").read_bytes().splitlines()]
training=splits["train"]
system=training[0]["messages"][0]
assert all(c["system"]==system["content"] for c in dev)
sets={"dev":[(c["id"],[system,dict(role="user",content=c["user"])]) for c in dev],
      "train":[(c["id"],c["messages"][:2])for c in training]}
old=Path("old-train.jsonl")
assert digest(old)==read("manifest.json")["parent_train_sha256"]
prior=[json.loads(s) for s in old.read_bytes().splitlines()]
sets["old"]=[(v["id"],v["messages"][:2])for v,u in zip(prior,training,strict=True) if v!=u]
assert [len(cases) for cases in sets.values()]==[144,224,7]
assert all([m["role"]for m in msg]==["system","user"] for cases in sets.values() for _,msg in cases)
torch.manual_seed(3407)
opts=dict(local_files_only=True,trust_remote_code=False)
tok=AutoTokenizer.from_pretrained(model_dir,**opts)
tok.padding_side="left"
base=AutoModelForCausalLM.from_pretrained(model_dir,dtype=torch.bfloat16,**opts).to("cuda").eval()
eos=base.generation_config.eos_token_id
stop=list(dict.fromkeys([tok.eos_token_id]+(eos if isinstance(eos,list) else [eos])))
assert set(stop)=={248044,248046}
cfg=GenerationConfig(do_sample=False,num_beams=1,max_new_tokens=384,pad_token_id=tok.pad_token_id,eos_token_id=stop,use_cache=True)
model=PeftModel.from_pretrained(base,adapter,is_trainable=False,local_files_only=True).eval()
assert model.active_adapters==["default"] and not model.training
weights=[v for name,v in model.named_parameters()if ".lora_B." in name]
assert len(weights)==len(run["lora_targets"]) and all(torch.isfinite(v).all() and torch.count_nonzero(v)for v in weights)
def record(x, f):
    print(json.dumps(x, ensure_ascii=False), file=f, flush=True)

def evaluate(name,cases):
    out = folder / (name+".jsonl")
    t0 = time.monotonic()
    with torch.inference_mode(), out.open("x") as f:
        for i in range(0,len(cases),8):
            group = cases[i:i+8]
            prompts = [tok.apply_chat_template(msg, tokenize=False, add_generation_prompt=True, enable_thinking=False)
                       for _,msg in group]
            inputs = tok(prompts,padding=True,add_special_tokens=False,return_tensors="pt").to("cuda")
            width = inputs["input_ids"].shape[1]
            assert width+384<=4096
            tokens = model.generate(**inputs, generation_config=cfg)
            for (code, msg), row in zip(group,tokens,strict=True):
                ids = row[width:].tolist()
                end = next((k for k,n in enumerate(ids) if n in stop),None)
                record(dict(id=code,prompt_sha256=hashlib.sha256(json.dumps(msg,ensure_ascii=False,sort_keys=True).encode()).hexdigest(),
                            answer=tok.decode(ids[:end], skip_special_tokens=True).strip(),
                            generation_tokens=len(ids) if end is None else end+1,
                            last_token=ids[-1] if end is None else ids[end],
                            finish_reason="length" if end is None else "stop"),f)
            print(name,i+len(group),flush=True)
    answers = list(map(json.loads,out.read_text().splitlines()))
    assert [a["id"] for a in answers] == [code for code,_ in cases]
    with (folder / (name+"-receipt.json")).open("x") as f:
        record(dict(rows=len(answers),natural_end=sum(x["finish_reason"]=="stop" for x in answers),
                    nonempty=sum(bool(x["answer"]) for x in answers), source=digest(Path(__file__)),
                    input_sha256=signed["split_sha256"]["train"], adapter_sha256=sha, revision=rev,
                    raw_sha256=digest(out),precision="BF16",batch=8,sample=False,thinking=False,
                    max_new_tokens=384,seed=3407,stop=stop, gpu=torch.cuda.get_device_name(),
                    torch=torch.__version__,transformers=transformers.__version__,peft=peft.__version__,
                    peak_bytes=torch.cuda.max_memory_allocated(),generation_seconds=time.monotonic()-t0),f)

def teacher(name,examples):
    """Probe the model conditional on the reference prefix, never as the measured answer."""
    path=folder/(name+".jsonl")
    with torch.inference_mode(),path.open("x") as out:
        for row in examples:
            ex=text_example(tok,row["messages"],4096)
            x=torch.tensor([ex["input_ids"]],device="cuda")
            first=next(i for i,t in enumerate(ex["labels"]) if t!=-100)
            target=[t for t in ex["labels"] if t!=-100]
            assert target[-1]==tok.eos_token_id and len(target)>1
            y=torch.tensor(target,device="cuda")
            scores=model(input_ids=x,use_cache=False).logits[0,first-1:first-1+len(target)].float()
            logp=scores.log_softmax(dim=-1)
            chosen=logp.gather(1,y[:,None]).squeeze(1)
            assert torch.isfinite(chosen).all()
            hits=(scores.argmax(-1)==y).tolist()
            record(dict(id=row["id"],tokens=len(target)-1,correct=sum(hits[:-1]),first=hits[0],
                first_rank=1+int((scores[0]>scores[0,target[0]]).sum()),eos=hits[-1],
                body_nll=float(-chosen[:-1].sum()),eos_nll=float(-chosen[-1])),out)
    return digest(path)
if stage=="smoke":
    validation=teacher("reload",splits["validation"][:1])
    write(folder/"ok.json",dict(sha256=sha,updated=len(weights),validation=validation))
else:
    for name,cases in sets.items():
        evaluate(name,cases)
    out={"adapter":teacher("teacher",training)}
    if arm=="A":
        with model.disable_adapter():
            out["base"]=teacher("teacher-base",training)
    write(folder/"diagnostics.json",out)
