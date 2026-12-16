"""会话和消息的内存存储。"""

from asyncio import Lock
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import HTTPException


class MemoryStore:
    def __init__(self):
        self.rows = {}
        self.locks = {}

    def save(self, row):
        self.rows[row["id"]] = row

    def create(self, owner):
        row = {
            "id": str(uuid4()),
            "owner": owner,
            "messages": [],
            "requests": {},
            "active": None,
        }
        self.locks[row["id"]] = Lock()
        self.save(row)
        return row

    @asynccontextmanager
    async def access(self, cid, owner):
        row = self.rows.get(cid)
        if not row or row["owner"] != owner:
            raise HTTPException(404, "找不到此会话")
        async with self.locks[cid]:
            yield row
