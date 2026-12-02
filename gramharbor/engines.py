import json
from pathlib import PurePosixPath

import aiohttp
from yarl import URL

from .config import UserError


class MissingJob(UserError):
    pass


class Aria:
    label = "Aria2"

    def __init__(self, http, endpoint, secret):
        self.http, self.endpoint, self.secret = http, endpoint, secret

    async def rpc(self, method, *params):
        payload = {"jsonrpc": "2.0", "id": "gramharbor", "method": "aria2." + method,
                   "params": [*(["token:" + self.secret] if self.secret else []), *params]}
        async with self.http.post(self.endpoint, json=payload, allow_redirects=False) as response:
            data = await response.json(content_type=None)
        if "error" in data:
            if method == "tellStatus" and "not found" in data["error"].get("message", "").lower():
                raise MissingJob("Aria2 no longer has this job.")
            raise UserError("Aria2 rejected the operation. Check RPC permissions and engine state.")
        return data["result"]

    async def health(self):
        return (await self.rpc("getVersion"))["version"]

    async def add(self, url, job_id, directory):
        options = {"gid": job_id, "dir": directory, "allow-overwrite": "false",
                   "auto-file-renaming": "false", "follow-torrent": "false",
                   "follow-metalink": "false", "enable-mmap": "false"}
        if await self.rpc("addUri", [url], options) != job_id:
            raise UserError("Aria2 returned an unexpected job ID.")

    async def inspect(self, job_id):
        data = await self.rpc("tellStatus", job_id, [
            "status", "dir", "totalLength", "completedLength", "downloadSpeed", "files",
            "errorCode", "connections",
        ])
        names = [PurePosixPath(f["path"]).name for f in data["files"] if f["path"]]
        return dict(state=data["status"], directory=data["dir"], name=names[0] if names else "",
                    done=data["status"] == "complete", total=int(data["totalLength"]),
                    current=int(data["completedLength"]), rate=int(data["downloadSpeed"]),
                    paths=[f["path"] for f in data["files"] if f["selected"] == "true"],
                    failed=data["status"] in {"error", "removed"},
                    error=data.get("errorCode"), peers=int(data.get("connections", 0)))

    async def control(self, action, job_id):
        await self.rpc({"pause": "forcePause", "resume": "unpause", "cancel": "forceRemove"}[action],
                       job_id)

    async def external(self):
        active = await self.rpc("tellActive", ["gid", "status"])
        waiting = await self.rpc("tellWaiting", 0, 20, ["gid", "status"])
        return [(item["gid"], item["status"]) for item in active + waiting]


class Qbit:
    label = "qBittorrent"

    def __init__(self, http, endpoint, username, password):
        self.http, self.base = http, endpoint.rstrip("/")
        self.username, self.password = username, password
        self.logged_in = False

    async def request(self, method, path, **options):
        if not self.logged_in:
            login = await self.request_raw("POST", "auth/login",
                                           data={"username": self.username, "password": self.password})
            if login not in {"Ok.", ""}:
                raise UserError("qBittorrent login failed.")
            self.logged_in = True
        try:
            return await self.request_raw(method, path, **options)
        except aiohttp.ClientResponseError as error:
            if error.status in {401, 403}:
                self.logged_in = False
            raise

    async def request_raw(self, method, path, **options):
        headers = {"Referer": self.base + "/", "Origin": str(URL(self.base).origin())}
        async with self.http.request(method, self.base + "/api/v2/" + path, headers=headers,
                                     allow_redirects=False, **options) as response:
            response.raise_for_status()
            if response.status >= 300:
                raise UserError("qBittorrent returned an unexpected redirect.")
            return (await response.text()).strip()

    async def health(self):
        return await self.request("GET", "app/version")

    async def entry(self, job_id):
        rows = json.loads(await self.request("GET", "torrents/info", params={"hashes": job_id}))
        if not rows:
            raise MissingJob("qBittorrent no longer has this job.")
        return rows[0]

    async def add(self, source, directory, tag, seed):
        data = aiohttp.FormData(default_to_multipart=True)
        data.add_field("savepath", directory)
        data.add_field("tags", tag)
        data.add_field("autoTMM", "false")
        if not seed:
            data.add_field("ratioLimit", "0")
        if isinstance(source, bytes):
            data.add_field("torrents", source, filename="source.torrent",
                           content_type="application/x-bittorrent")
        else:
            data.add_field("urls", source)
        response = await self.request("POST", "torrents/add", data=data)
        if response in {"Ok.", ""}:
            return
        try:
            outcome = json.loads(response)
        except ValueError:
            raise UserError("qBittorrent rejected the torrent.")
        if (not isinstance(outcome, dict) or outcome.get("failure_count")
                or not (outcome.get("success_count") or outcome.get("pending_count"))):
            raise UserError("qBittorrent rejected the torrent.")

    async def inspect(self, job_id):
        row = await self.entry(job_id)
        paths = []
        if row["progress"] >= 1:
            files = json.loads(await self.request("GET", "torrents/files", params={"hash": job_id}))
            paths = [row["save_path"].rstrip("/") + "/" + f["name"] for f in files if f["priority"]]
        return dict(state=row["state"], directory=row["save_path"], tags=row["tags"],
                    name=row.get("name", ""),
                    done=row["progress"] >= 1, paths=paths, current=int(row["completed"]),
                    total=int(row["total_size"]), rate=int(row["dlspeed"]), peers=row["num_leechs"],
                    seeds=row["num_seeds"], failed=row["state"] in {"error", "missingFiles"})

    async def control(self, action, job_id):
        operation = "start" if action == "resume" else "stop"
        await self.request("POST", "torrents/" + operation, data={"hashes": job_id})

    async def delete(self, job_id):
        await self.request("POST", "torrents/delete", data={"hashes": job_id, "deleteFiles": "false"})

    async def external(self):
        rows = json.loads(await self.request("GET", "torrents/info", params={"limit": "30"}))
        return [(row["hash"], row["state"]) for row in rows]
