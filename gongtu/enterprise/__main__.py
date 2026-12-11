"""Create individual accounts for a local enterprise workspace."""

import argparse
import getpass
from sqlite3 import IntegrityError

from pydantic import TypeAdapter

from ..runtime import RUNTIME
from ..store import Store
from .schema import migrate
from .security import Access, Role, SignIn


def main():
    parser = argparse.ArgumentParser(description="在当前工作区新增企业工作台账号")
    parser.add_argument("username")
    parser.add_argument("role", choices=["viewer", "operator", "reviewer", "admin"])
    parser.add_argument("--name")
    args = parser.parse_args()
    password = getpass.getpass("口令（至少 12 字符）: ")
    if getpass.getpass("确认口令: ") != password:
        parser.error("两次口令不一致")
    try:
        user = SignIn(username=args.username, password=password)
    except ValueError:
        parser.error("账号格式或口令长度不符合要求")
    store = Store(RUNTIME / "inspections.sqlite3")
    migrate(store)
    try:
        Access(store).create_user(user.username, (args.name or user.username)[:100],
                                  TypeAdapter(Role).validate_python(args.role), user.password)
    except IntegrityError:
        parser.error("账号已存在")
    print("账号已创建。")


if __name__ == "__main__":
    main()
