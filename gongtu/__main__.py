import argparse

import uvicorn

parser = argparse.ArgumentParser(description="启动本机工途智答")
parser.add_argument("--port", type=int, default=5318)
args = parser.parse_args()
uvicorn.run("gongtu.app:create_app", factory=True, host="127.0.0.1", port=args.port, workers=1)
