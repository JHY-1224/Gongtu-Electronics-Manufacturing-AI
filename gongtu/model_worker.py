"""One network-disabled MLX inference per process."""

import contextlib
import json
import sys
from pathlib import Path


def infer(mode, weights, job):
    if mode == "text":
        from mlx_lm import load, stream_generate

        model, tokenizer = load(str(weights), tokenizer_config={"trust_remote_code": False})
        messages = [
            {"role": "system", "content": job["system"]},
            {"role": "user", "content": job["prompt"]},
        ]
        tokens = tokenizer.apply_chat_template(
            messages, tokenize=True, add_generation_prompt=True, enable_thinking=False,
            return_dict=False,
        )
        if len(tokens) > 4096:
            raise ValueError("文本上下文超出 4096 tokens")
        stream = stream_generate(model, tokenizer, prompt=tokens, max_tokens=384)
    else:
        from mlx_vlm import load, stream_generate
        from mlx_vlm.prompt_utils import apply_chat_template

        model, processor = load(str(weights), trust_remote_code=False)
        prompt = apply_chat_template(
            processor, model.config, job["system"] + "\n\n" + job["prompt"], num_images=1
        )
        stream = stream_generate(
            model, processor, prompt, image=[job["image"]], max_tokens=448, temperature=0.0
        )

    text = []
    last = None
    for item in stream:
        text.append(item.text)
        last = item
    if not last:
        raise RuntimeError("模型没有返回生成状态")
    return {
        "answer": "".join(text).strip(),
        "finish_reason": getattr(last, "finish_reason", None),
        "prompt_tokens": getattr(last, "prompt_tokens", None),
        "generation_tokens": getattr(last, "generation_tokens", None),
    }


def main():
    mode, path = sys.argv[1:]
    job = json.load(sys.stdin)
    with contextlib.redirect_stdout(sys.stderr):
        import mlx.core as mx

        if not mx.metal.is_available():
            raise RuntimeError("当前进程无法访问 Metal")
        result = infer(mode, Path(path), job)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
