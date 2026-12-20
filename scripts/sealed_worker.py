"""One process per CUDA environment. Only the private gateway speaks this protocol."""
import base64
import contextlib
import io
import json
import re
import sys
import tempfile
import wave
from pathlib import Path


class InvalidInput(Exception):
    pass


def text_worker(root):
    # Use the hash-checked private runner and reviewed examples. Never open evaluation files.
    sys.path.insert(0, str(root / "v13"))
    from inference import Runner, load_cards, read
    from profiles import Prompts
    from gongtu.answer_policy import voice_revision_request

    package = root / "v13"
    meta = read(package / "manifest.json")
    profiles = Prompts(meta["original"], load_cards(package / "examples.jsonl", meta))
    runner = Runner(root / "text", package / "adapter", meta)

    def generate(messages):
        try:
            reply, = runner.generate([messages])
        except RuntimeError as exc:
            if str(exc) == "Context too long":
                raise InvalidInput from None
            raise
        if reply["finish_reason"] != "stop" or not reply["answer"]:
            raise InvalidInput
        return reply

    def predict(job):
        messages = [{"role": "system", "content": job["system"]}, {"role": "user", "content": job["prompt"]}]
        topic = None
        if question := job.get("question"):
            example, topic = profiles.build(question, "notes")
            if topic:
                messages[0]["content"] += example[0]["content"][len(meta["original"]):]
        reply = generate(messages)
        if transcript := job.get("review"):
            messages.extend([{"role": "assistant", "content": reply["answer"]},
                             {"role": "user", "content": voice_revision_request(transcript)}])
            reply = generate(messages)
        return dict(reply, teaching_topic=topic, voice_reviewed=bool(job.get("review")),
                    adapter_sha256=meta["adapter"]["adapter_model.safetensors"])
    return predict


def validated_box(reply):
    if not re.fullmatch(r"\[\s*\d+\s*,\s*\d+\s*,\s*\d+\s*,\s*\d+\s*\]", reply):
        return None
    try:
        left, top, right, bottom = json.loads(reply)
    except ValueError:
        return None
    w, h = right - left, bottom - top
    if 0 <= left < right <= 1000 and 0 <= top < bottom <= 1000 and w*h <= 250000 and max(w,h) <= 850:
        return [left, top, right, bottom]
    return None


def vision_worker(root):
    import torch
    from PIL import Image
    from peft import PeftModel
    from transformers import AutoProcessor, AutoModelForImageTextToText, GenerationConfig

    torch.manual_seed(3407)
    offline = dict(trust_remote_code=False, local_files_only=True)
    processor = AutoProcessor.from_pretrained(root / "vision", **offline)
    base = AutoModelForImageTextToText.from_pretrained(root / "vision", dtype=torch.bfloat16, **offline).to("cuda").eval()
    model = PeftModel.from_pretrained(base, root / "primary", adapter_name="primary", is_trainable=False, **offline)
    model.load_adapter(root / "auxiliary", adapter_name="auxiliary", is_trainable=False, local_files_only=True)
    model.eval()
    tok = processor.tokenizer
    eos = base.generation_config.eos_token_id
    stops = list(dict.fromkeys([tok.eos_token_id] + (eos if isinstance(eos, list) else [eos])))

    @torch.inference_mode()
    def generate(adapter, photos, system, prompt, limit):
        model.set_adapter(adapter)
        model.requires_grad_(False)
        if model.active_adapters != [adapter] or model.training:
            raise RuntimeError("视觉适配器未激活")
        content = [{"type": "image"} for _ in photos] + [{"type": "text", "text": prompt}]
        messages = [{"role": "system", "content": [{"type": "text", "text": system}]},
                    {"role": "user", "content": content}]
        rendered = tok.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
        inputs = processor(text=rendered, images=photos, return_tensors="pt",
                           size={"shortest_edge": 65536, "longest_edge": 1572864}).to("cuda")
        width = inputs["input_ids"].shape[1]
        if width + limit > 4096:
            raise InvalidInput
        config = GenerationConfig(do_sample=False, num_beams=1, max_new_tokens=limit,
                                  pad_token_id=tok.pad_token_id, eos_token_id=stops, use_cache=True)
        tokens = model.generate(**inputs, generation_config=config)[0, width:].tolist()
        if not tokens or tokens[-1] not in stops:
            if adapter == "auxiliary":
                return ""
            raise InvalidInput
        return tok.decode(tokens, skip_special_tokens=True).strip()

    def predict(job):
        photo = Image.open(io.BytesIO(base64.b64decode(job["image"]))).convert("RGB")
        photos = [photo]
        prompt = job["prompt"]
        adapters = ["primary"]
        box = None
        if re.search(r"裸板|光板|裸铜|bare.board", prompt, re.I):
            raw = generate("auxiliary", photos, "你判读裸板 AOI 光学原图中的可见缺陷。按实际图像证据判断。",
                           "沿铜线、铜边、焊盘和周围暗色间隔检查断口、异物、凸铜、缺口或明显污斑。"
                           "规律圆孔、正常转折和连续而平顺的边缘无需框选。"
                           "如果有一处明显异常，只输出紧贴该异常的矩形 [左,上,右,下]。"
                           "坐标相对于当前图片，左上是(0,0)，右下是(1000,1000)，四项均为整数。"
                           "如果未见明确外观异常，只输出 NONE。", 48)
            adapters.insert(0, "auxiliary")
            box = validated_box(raw.removesuffix("。"))
            if box:
                prompt += f"\n请复核候选框 {box}（千分比坐标），只报告原图能证实的现象。"
            else:
                prompt += "\n定位不足，不能据此判定无缺陷。"
        if job.get("reference"):
            photos.append(Image.open(io.BytesIO(base64.b64decode(job["reference"]))).convert("RGB"))
            prompt += "\n第一张为待检图，第二张是用户核验的正常参照。先核对构型和位置，无法对应时说明局限。"
        answer = generate("primary", photos, job["system"], prompt, 384)
        if not answer:
            raise InvalidInput
        return dict(answer=answer, finish_reason="stop", adapters=adapters, candidate_box=box,
                    reference_used=len(photos) == 2)
    return predict


def decode_audio(job, destination):
    import av
    formats = {".wav":"wav", ".webm":"matroska", ".m4a":"mov", ".mp3":"mp3",
               ".ogg":"ogg", ".opus":"ogg", ".flac":"flac"}
    total = 0
    try:
        raw = io.BytesIO(base64.b64decode(job["audio"], validate=True))
        resample = av.AudioResampler(format="s16", layout="mono", rate=16000)
        with av.open(raw, format=formats[job["suffix"]], options={"protocol_whitelist":"pipe"}) as src, \
                wave.open(str(destination), "wb") as out:
            out.setparams((1, 2, 16000, 0, "NONE", ""))
            for frame in src.decode(audio=0):
                for chunk in resample.resample(frame):
                    total += chunk.samples
                    if total > 960000:
                        raise InvalidInput
                    out.writeframes(chunk.to_ndarray().tobytes())
            for chunk in resample.resample(None):
                total += chunk.samples
                out.writeframes(chunk.to_ndarray().tobytes())
    except (av.error.FFmpegError, IndexError, KeyError, ValueError, TypeError):
        raise InvalidInput from None
    if not 0 < total <= 960000:
        raise InvalidInput
    return round(total/16000, 3)


def speech_worker(root):
    import torch
    from qwen_asr import Qwen3ASRModel
    from gongtu.asr_context import ASR_CONTEXT, ASR_CONTEXT_SHA256, normalize_terms
    from gongtu.asr_guard import audio_rejection, prompt_echo
    from gongtu.asr_identifiers import correct_identifiers, retry_parameters, needs_auxiliary

    model = Qwen3ASRModel.from_pretrained(str(root / "asr"), local_files_only=True, dtype=torch.bfloat16,
                                         device_map="cuda:0", max_inference_batch_size=1, max_new_tokens=256)
    model.model.generation_config.do_sample = False

    @torch.inference_mode()
    def recognize(path, context):
        result, = model.transcribe(audio=str(path), context=context, language="Chinese", return_time_stamps=False)
        raw = result.text.strip()
        if not raw or prompt_echo(raw, context, ASR_CONTEXT):
            raise InvalidInput
        return raw

    def predict(job):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "speech.wav"
            duration = decode_audio(job, path)
            if audio_rejection(path):
                raise InvalidInput
            raw = recognize(path, ASR_CONTEXT)
            draft, edits = normalize_terms(raw)
            retry = ""
            failed = False
            if params := retry_parameters(draft):
                context, rate = params
                if rate != 16000:
                    with wave.open(str(path)) as src, wave.open(str(Path(tmp)/"retry.wav"), "wb") as dst:
                        dst.setparams(src.getparams())
                        dst.setframerate(rate)
                        dst.writeframes(src.readframes(src.getnframes()))
                    path = Path(tmp)/"retry.wav"
                try:
                    retry = recognize(path, context)
                except InvalidInput:
                    failed = True
            text, corrected, suggestions = correct_identifiers(draft, retry)
            return dict(transcript=text, model_transcript=raw, term_corrections=edits+corrected,
                        identifier_suggestions=suggestions, retry_transcript=retry, retry_error=failed,
                        auxiliary_error=bool(needs_auxiliary(draft, suggestions)), auxiliary_model=None,
                        duration_seconds=duration, asr_context_sha256=ASR_CONTEXT_SHA256, review_intervals=[])
    return predict


def tts_worker(root):
    import torch
    import soundfile
    import numpy as np
    from qwen_tts import Qwen3TTSModel

    model = Qwen3TTSModel.from_pretrained(str(root / "tts"), local_files_only=True, dtype=torch.bfloat16,
                                         device_map="cuda:0", attn_implementation="sdpa")

    @torch.inference_mode()
    def predict(job):
        if not 0 < len(job["text"]) <= 1600:
            raise InvalidInput
        torch.manual_seed(34100)
        chunks = []
        for part in re.findall(r".{1,86}(?:[。！？；，\n]|$)|.{1,86}", job["text"], re.S):
            waves, rate = model.generate_custom_voice(text=part, language="Chinese", speaker="Serena", max_new_tokens=1024)
            chunks.extend(waves)
        data = np.concatenate(chunks)
        if data.ndim != 1 or not np.isfinite(data).all() or not np.any(np.abs(data) > 1e-4):
            raise InvalidInput
        audio = io.BytesIO()
        soundfile.write(audio, data, rate, format="WAV", subtype="PCM_16")
        return dict(audio=base64.b64encode(audio.getvalue()).decode(), voice="Serena")
    return predict


def main():
    role, folder = sys.argv[1:]
    stream = sys.stdout
    with contextlib.redirect_stdout(sys.stderr):
        worker = dict(text=text_worker, vision=vision_worker, speech=speech_worker, tts=tts_worker)[role](Path(folder))
        for line in sys.stdin:
            try:
                job = json.loads(line)
                if any(isinstance(v, str) and ("<|" in v or "|>" in v) for v in job.values()):
                    raise InvalidInput
                response = {"result": worker(job)}
            except InvalidInput:
                response = {"invalid": True}
            except Exception as error:
                print(role, "inference failed", type(error).__name__, file=sys.stderr)
                response = {"error": True}
            print(json.dumps(response), file=stream, flush=True)


if __name__ == "__main__":
    main()
