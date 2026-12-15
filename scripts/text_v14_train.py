"""Isolated Qwen3.5-9B text experiment. Requires a separate private sign-off and sync receipt."""
import argparse
import json
import math
import os
import time
from hashlib import sha256
from pathlib import Path
from verify_text_v14 import verify_public, verify_bundle
from scripts.gongtu_readiness.train_lora import signed_inputs, text_example, verify_model, official_metadata, official_pins, digest, PROJECT

if not __debug__:
    raise RuntimeError("Integrity checks required")
os.umask(0o077)
root = Path.cwd()
def read(path):
    return json.loads(Path(path).read_bytes())
def write(path, obj):
    with Path(path).open("x") as stream:
        json.dump(obj, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
def inputs(arm, sync=True):
    manifest, index = verify_public()
    verify_bundle(root, manifest, index)
    data, approval = signed_inputs(root/"inputs", "text", root/"text-approval.json")
    assert approval["dataset_version"] == manifest["version"]
    assert approval["review_manifest_sha256"] == digest(root/"manifest.json")
    assert approval["probe_sha256"] == digest(root/"probe.jsonl")
    assert approval["config_sha256"] == digest(root/"text-config.json")
    assert {k: len(v) for k,v in data.items()} == approval["split_counts"] == {"train":224,"validation":24}
    if sync:
        receipt = read("sync.json")
        assert receipt["mac"] == receipt["cloud"] == receipt["github"] == approval["review_manifest_sha256"]
        assert receipt["approval"] == digest(root/"text-approval.json")
        assert receipt["bundle"] == digest(root/"pack.sha")
        assert len(receipt["commit"]) == 40
    return data, approval, read("text-config.json")[arm]
def model_info():
    model, rev = verify_model(PROJECT, root/"models", "text")
    assert rev == read("manifest.json")["revision"]
    meta = official_metadata("text", model, official_pins()["text"])
    assert meta["architecture"]["verified"] and meta["architecture"]["weight_index_matches_pinned_shards"]
    assert meta["all_pinned_files_verified"] and not meta["unexpected_weight_or_adapter_files"]
    assert meta["actual_weight_shards_verified"] == meta["weight_shards"]
    return model, rev, {n:r["sha256"] for n,r in meta["files"].items()}
def projections(model, extended):
    import torch
    names = [n for n,m in model.named_modules() if isinstance(m,torch.nn.Linear)]
    shared = [n for n in names if n.endswith((".self_attn.q_proj",".self_attn.v_proj"))]
    extra = [n for n in names if n.endswith(".linear_attn.out_proj")]
    assert len(shared)==16 and len(extra)==24, (len(shared),len(extra))
    assert len({k.rsplit(".",2)[0] for k in shared+extra}) == 32
    return shared + (extra if extended else [])
def initialize(model, cfg):
    import torch
    init = {}
    for n,layer in model.named_modules():
        if not hasattr(layer,"lora_A") or "default" not in layer.lora_A:
            continue
        a,b = layer.lora_A["default"].weight,layer.lora_B["default"].weight
        expected = cfg["linear_out_rank"] if n.endswith(".linear_attn.out_proj") else cfg["rank"]
        assert a.shape[0] == b.shape[1] == expected and layer.scaling["default"] == 1
        # Seed each named factor independently so adding layers does not shift any shared initialization.
        seed = int.from_bytes(sha256((str(cfg["seed"])+n).encode()).digest()[:8],"little") % (2**63)
        gen = torch.Generator(device="cpu").manual_seed(seed)
        mat = torch.empty(tuple(a.shape),device="cpu",dtype=torch.float32)
        torch.nn.init.kaiming_uniform_(mat,a=math.sqrt(5),generator=gen)
        with torch.no_grad():
            a.copy_(mat)
            b.zero_()
        assert torch.count_nonzero(b)==0
        init[n] = sha256(a.detach().cpu().float().numpy().tobytes()).hexdigest()
    return init

def run(arm,smoke):
    from transformers import AutoModelForCausalLM, AutoTokenizer, Trainer, TrainingArguments, default_data_collator, set_seed
    from peft import LoraConfig, get_peft_model
    import torch, transformers, peft
    start=time.monotonic()
    data,approval,cfg = inputs(arm)
    path,rev,base = model_info()
    assert torch.cuda.is_available() and torch.cuda.is_bf16_supported()
    folder = root/("smoke" if smoke else arm)
    folder.mkdir()
    set_seed(cfg["seed"])
    kwargs = dict(local_files_only=True,trust_remote_code=False)
    tok = AutoTokenizer.from_pretrained(path,**kwargs)
    material = {s:[text_example(tok,r["messages"],4096) for r in rs] for s,rs in data.items()}
    ids = {tuple(ex["input_ids"]):r["id"] for ex,r in zip(material["train"],data["train"],strict=True)}
    assert len(ids)==224
    model=AutoModelForCausalLM.from_pretrained(path,dtype=torch.bfloat16,**kwargs)
    model.config.use_cache=False
    targets=projections(model,arm=="B")
    model.enable_input_require_grads()
    patterns = {} if arm=="A" else {"out_proj":cfg["linear_out_rank"]}
    alphas = {} if arm=="A" else {"out_proj":cfg["linear_out_alpha"]}
    model=get_peft_model(model,LoraConfig(r=cfg["rank"],lora_alpha=cfg["alpha"],lora_dropout=cfg["dropout"],
        rank_pattern=patterns,alpha_pattern=alphas,target_modules=targets,bias="none",task_type="CAUSAL_LM"))
    init=initialize(model,cfg)
    assert len(init)==len(targets)
    params=sum(p.numel() for p in model.parameters() if p.requires_grad)
    assert all(".lora_" in n for n,p in model.named_parameters() if p.requires_grad)
    if arm=="B" and not smoke:
        prior=read("A/run.json")
        assert {n:init[n] for n in prior["initial"]}==prior["initial"]
    order=[]
    class AuditTrainer(Trainer):
        def training_step(self,model,inputs,*args,**kwargs):
            order.append(ids[tuple(inputs["input_ids"][0].tolist())])
            return super().training_step(model,inputs,*args,**kwargs)
    args=TrainingArguments(output_dir=str(folder/"checkpoints"),bf16=True,per_device_train_batch_size=1,
        per_device_eval_batch_size=1,gradient_accumulation_steps=1 if smoke else cfg["accumulation"],
        num_train_epochs=cfg["epochs"],max_steps=1 if smoke else -1,learning_rate=cfg["learning_rate"],
        lr_scheduler_type="linear",seed=cfg["seed"],gradient_checkpointing=True,remove_unused_columns=False,
        prediction_loss_only=True,label_names=["labels"],eval_strategy="no" if smoke else "epoch",
        save_strategy="no" if smoke else "epoch",logging_steps=1,report_to=[])
    trainer=AuditTrainer(model=model,train_dataset=material["train"],eval_dataset=material["validation"],
                         data_collator=default_data_collator,args=args)
    result=trainer.train()
    assert math.isfinite(result.training_loss) and result.global_step==(1 if smoke else 28)
    val={} if smoke else trainer.evaluate()
    if not smoke:
        assert math.isfinite(val["eval_loss"]) and sorted(order)==sorted(ids.values())
        if arm=="B":assert order==prior["sample_order"]
    model.save_pretrained(folder/"adapter",safe_serialization=True,save_embedding_layers=False)
    checks={f.name:digest(f) for f in (folder/"adapter").iterdir() if f.is_file()}
    write(folder/"trainer-log.json",trainer.state.log_history)
    write(folder/"run.json",dict(status="completed",arm=arm,smoke_only=smoke,revision=rev,base_file_digests=base,
        config=cfg,approval_sha256=digest(root/"text-approval.json"),data=approval["split_sha256"],lora_targets=targets,
        initial=init,trainable=params,sample_order=order,steps=result.global_step,loss=result.training_loss,
        validation=val,adapter_sha256=checks,gpu=torch.cuda.get_device_name(),peak=torch.cuda.max_memory_allocated(),
        elapsed=time.monotonic()-start,torch=torch.__version__,transformers=transformers.__version__,peft=peft.__version__))
if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("arm",choices=["A","B"])
    parser.add_argument("--smoke", action="store_true")
    opt=parser.parse_args()
    run(opt.arm,opt.smoke)
