"""Bounded read-only MPRIS album art. Never expose source URLs to a browser."""
import asyncio
from dataclasses import dataclass
import ipaddress
import os
from pathlib import Path
import re
import socket
import stat
from urllib.parse import urlsplit, unquote_to_bytes

import aiohttp
from aiohttp.abc import AbstractResolver

MAX_BYTES = 2 * 1024 * 1024
MAX_DIMENSION = 4096
JPEG_SOF = {0xc0, 0xc1, 0xc2, 0xc3, 0xc5, 0xc6, 0xc7, 0xc9, 0xca, 0xcb, 0xcd, 0xce, 0xcf}


@dataclass(frozen=True, slots=True)
class Artwork:
    mime: str
    data: bytes


def artwork_kind(url):
    if not isinstance(url, str) or not url or len(url) > 4096 or any(ord(c) < 32 for c in url):
        return ""
    try:
        parsed = urlsplit(url)
        if parsed.scheme == "file" and parsed.netloc in ("", "localhost") and parsed.path.startswith("/") and not (parsed.query or parsed.fragment):
            return "local"
        if parsed.scheme == "https" and parsed.hostname and parsed.username is None and parsed.password is None and not parsed.fragment and parsed.port in (None, 443):
            host = parsed.hostname
            # DNS names only; IP literals bypass aiohttp's resolver.
            if re.fullmatch(r"[a-zA-Z0-9.-]+", host) and "." in host:
                try:
                    ipaddress.ip_address(host)
                except ValueError:
                    return "online" if not host.endswith(".") else ""
    except ValueError:
        pass
    return ""


def _dimensions(data):
    if (len(data) >= 33 and data[:8] == b"\x89PNG\r\n\x1a\n" and
            data[8:16] == b"\x00\x00\x00\x0dIHDR"):
        pos = 8
        while pos + 12 <= len(data):
            size = int.from_bytes(data[pos:pos+4],"big")
            kind = data[pos+4:pos+8]
            pos += size + 12
            if pos > len(data) or kind == b"acTL":
                return None
            if kind == b"IEND" and size == 0 and pos == len(data):
                return "image/png", int.from_bytes(data[16:20],"big"), int.from_bytes(data[20:24],"big")
        return None
    if data[:2] == b"\xff\xd8":
        pos = 2
        while pos < len(data):
            if data[pos] != 0xff:
                break
            while pos < len(data) and data[pos] == 0xff:
                pos += 1
            if pos >= len(data):
                break
            marker = data[pos]
            pos += 1
            if marker in (0xda,0xd9) or pos+2 > len(data):
                break
            size = int.from_bytes(data[pos:pos+2],"big")
            if size < 2 or pos+size > len(data):
                break
            if marker in JPEG_SOF and size >= 8:
                return "image/jpeg", int.from_bytes(data[pos+5:pos+7],"big"), int.from_bytes(data[pos+3:pos+5],"big")
            pos += size
    if len(data) >= 30 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        if int.from_bytes(data[4:8],"little") + 8 != len(data):
            return None
        kind = data[12:16]
        if kind == b"VP8X" and int.from_bytes(data[16:20],"little") == 10:
            # Only still artwork (no animated WebP).
            if data[20] & 0x02:
                return None
            return "image/webp", 1+int.from_bytes(data[24:27],"little"), 1+int.from_bytes(data[27:30],"little")
        if kind == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
            return "image/webp", int.from_bytes(data[26:28],"little") & 0x3fff, int.from_bytes(data[28:30],"little") & 0x3fff
        if kind == b"VP8L" and data[20] == 0x2f:
            packed=int.from_bytes(data[21:25],"little")
            return "image/webp", 1+(packed&0x3fff), 1+((packed>>14)&0x3fff)
    return None


def validate_artwork(data):
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_BYTES:
        return None
    info = _dimensions(data)
    if info is None:
        return None
    mime, width, height = info
    if not 1 <= width <= MAX_DIMENSION or not 1 <= height <= MAX_DIMENSION:
        return None
    return Artwork(mime, data)


def read_local_artwork(url):
    if artwork_kind(url) != "local":
        return None
    try:
        path = Path(os.fsdecode(unquote_to_bytes(urlsplit(url).path))).resolve(strict=True)
        # Restrict reads to the user's files/cache, common temporary artwork
        # locations and the user's runtime directory. Never read devices/FIFOs.
        roots = (Path.home().resolve(), Path("/tmp").resolve(),
                 Path(f"/run/user/{os.getuid()}").resolve())
        if not any(path.is_relative_to(root) for root in roots):
            return None
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or not 0 < st.st_size <= MAX_BYTES:
                return None
            return validate_artwork(f.read(MAX_BYTES+1))
    except (OSError, ValueError, RuntimeError):
        return None


def _public_address(host):
    try:
        address = ipaddress.ip_address(host)
        return address.version == 4 and address.is_global and not (address.is_multicast or address.is_reserved or address.is_unspecified)
    except ValueError:
        return False


class PublicResolver(AbstractResolver):
    """Return only numeric public destinations; reject mixed private answers."""
    async def resolve(self, host, port=0, family=socket.AF_INET):
        loop = asyncio.get_running_loop()
        infos = await loop.getaddrinfo(host,port,family=family,type=socket.SOCK_STREAM)
        if not infos or any(not _public_address(info[4][0]) for info in infos):
            raise OSError("Non-public artwork destination")
        return [dict(hostname=host,host=info[4][0],port=info[4][1],
                     family=info[0],proto=info[2],flags=socket.AI_NUMERICHOST) for info in infos]

    async def close(self):
        pass


async def read_online_artwork(url):
    if artwork_kind(url) != "online":
        return None
    try:
        connector = aiohttp.TCPConnector(resolver=PublicResolver(),family=socket.AF_INET,use_dns_cache=False)
        timeout = aiohttp.ClientTimeout(total=4)
        # No proxy, cookies, redirects, Twitch credentials or local URLs.
        async with aiohttp.ClientSession(connector=connector, timeout=timeout,
                                         trust_env=False, cookie_jar=aiohttp.DummyCookieJar(),
                                         auto_decompress=False) as session:
            async with session.get(url,allow_redirects=False,
                                   headers={"Accept":"image/png, image/jpeg, image/webp",
                                            "Accept-Encoding":"identity"}) as response:
                if response.status != 200 or (response.content_length is not None and response.content_length > MAX_BYTES):
                    return None
                if response.headers.get("Content-Encoding","identity").lower() != "identity":
                    return None
                if response.content_type not in ("image/png","image/jpeg","image/webp","application/octet-stream"):
                    return None
                data = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    data.extend(chunk)
                    if len(data) > MAX_BYTES:
                        return None
                return validate_artwork(bytes(data))
    except (aiohttp.ClientError, OSError, ValueError, TimeoutError):
        return None


async def load_artwork(url, *, allow_online=False):
    kind = artwork_kind(url)
    if kind == "local":
        return await asyncio.to_thread(read_local_artwork,url)
    if kind == "online" and allow_online:
        return await read_online_artwork(url)
    return None
