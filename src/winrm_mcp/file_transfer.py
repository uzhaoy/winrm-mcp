from __future__ import annotations

import hashlib
import json
import tempfile
import uuid
from pathlib import Path, PureWindowsPath
from typing import Any

from .encoding import ps_quote
from .session import run_ps_raw, run_session_script


def sha256_local(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest().lower()


def sha256_remote(remote_path: str) -> tuple[bool, str]:
    r = run_ps_raw(f"(Get-FileHash -LiteralPath {ps_quote(remote_path)} -Algorithm SHA256).Hash.ToLower()")
    if not r["ok"]:
        return False, ""
    lines = [line.strip() for line in r.get("stdout", "").splitlines() if line.strip()]
    return (True, lines[-1].lower()) if lines else (False, "")


def copy_to_guest(local_path: str, remote_path: str, overwrite: bool = True, verify_hash: bool = True) -> dict[str, Any]:
    """Copy a local host file to the guest through a PSSession."""
    src = Path(local_path)
    if not src.is_file():
        raise RuntimeError(f"Local file not found: {local_path}")

    total = src.stat().st_size
    remote_parent = str(PureWindowsPath(remote_path).parent)
    remote_tmp = f"{remote_path}.mcp_tmp_{uuid.uuid4().hex}"
    local_hash = sha256_local(src) if verify_hash else None

    body = f"""
  Invoke-Command -Session $session -ScriptBlock {{
    New-Item -ItemType Directory -Force -Path {ps_quote(remote_parent)} | Out-Null
    if ((Test-Path -LiteralPath {ps_quote(remote_path)}) -and -not ${str(overwrite).lower()}) {{
      throw 'Remote file exists'
    }}
    Remove-Item -LiteralPath {ps_quote(remote_tmp)} -Force -ErrorAction SilentlyContinue
  }}
  Copy-Item -Path {ps_quote(str(src))} -Destination {ps_quote(remote_tmp)} -ToSession $session -Force -ErrorAction Stop
  $remoteLength = [long](Invoke-Command -Session $session -ScriptBlock {{
    (Get-ChildItem -LiteralPath {ps_quote(remote_tmp)} -ErrorAction Stop).Length
  }})
  [pscustomobject]@{{ length = $remoteLength; remote_tmp = {ps_quote(remote_tmp)} }} | ConvertTo-Json -Compress
"""
    res = run_session_script(body)
    if not res["ok"]:
        return res

    try:
        payload = json.loads(res["stdout"].strip().splitlines()[-1])
        remote_size = int(payload["length"])
    except Exception:
        return {"ok": False, "error": "failed to parse copy result", "stdout": res.get("stdout", ""), "stderr": res.get("stderr", "")}

    if remote_size != total:
        run_ps_raw(f"Remove-Item -LiteralPath {ps_quote(remote_tmp)} -Force -ErrorAction SilentlyContinue")
        return {
            "ok": False,
            "error": "remote size mismatch",
            "local_path": local_path,
            "remote_path": remote_path,
            "remote_tmp": remote_tmp,
            "local_size": total,
            "remote_size": remote_size,
        }

    result: dict[str, Any] = {
        "ok": True,
        "local_path": local_path,
        "remote_path": remote_path,
        "remote_tmp": remote_tmp,
        "bytes": total,
    }

    if verify_hash:
        ok, remote_hash = sha256_remote(remote_tmp)
        result["hash_ok"] = ok and (local_hash == remote_hash)
        result["local_sha256"] = local_hash
        result["remote_sha256"] = remote_hash if ok else "error"
        if not result["hash_ok"]:
            result["ok"] = False
            run_ps_raw(f"Remove-Item -LiteralPath {ps_quote(remote_tmp)} -Force -ErrorAction SilentlyContinue")
            return result

    finalize = (
        f"if ((Test-Path -LiteralPath {ps_quote(remote_path)}) -and -not ${str(overwrite).lower()}) "
        f"{{ Remove-Item -LiteralPath {ps_quote(remote_tmp)} -Force -ErrorAction SilentlyContinue; throw 'Remote file exists' }}; "
        f"Move-Item -LiteralPath {ps_quote(remote_tmp)} -Destination {ps_quote(remote_path)} -Force; 'ok'"
    )
    final = run_ps_raw(finalize)
    if not final["ok"]:
        final["remote_tmp"] = remote_tmp
        return final
    result["remote_tmp"] = None
    return result


def test_file_copy() -> dict[str, Any]:
    data = bytes(range(256)) * 128
    with tempfile.NamedTemporaryFile(delete=False, suffix=".bin") as tf:
        tf.write(data)
        tmp_local = tf.name
    remote_tmp = r"C:\Windows\Temp\winrm_mcp_test.bin"
    try:
        res = copy_to_guest(tmp_local, remote_tmp, overwrite=True, verify_hash=True)
    finally:
        Path(tmp_local).unlink(missing_ok=True)
        run_ps_raw(f"Remove-Item -LiteralPath {ps_quote(remote_tmp)} -Force -ErrorAction SilentlyContinue")
    return {"ok": res.get("ok", False), "hash_ok": res.get("hash_ok", False), "bytes": res.get("bytes"), "detail": res}


def copy_from_guest(remote_path: str, local_path: str, overwrite: bool = True, verify_hash: bool = True) -> dict[str, Any]:
    dst = Path(local_path)
    if dst.exists() and not overwrite:
        raise RuntimeError(f"Local file exists: {local_path}")
    dst.parent.mkdir(parents=True, exist_ok=True)

    size_res = run_ps_raw(
        f"if (!(Test-Path -LiteralPath {ps_quote(remote_path)})) {{ throw 'Remote file not found' }}; "
        f"(Get-Item -LiteralPath {ps_quote(remote_path)}).Length"
    )
    if not size_res["ok"]:
        return size_res
    total = int(size_res["stdout"].strip().splitlines()[-1])

    remote_hash = None
    if verify_hash:
        ok, remote_hash_value = sha256_remote(remote_path)
        if not ok:
            return {"ok": False, "error": "failed to hash remote file", "remote_path": remote_path}
        remote_hash = remote_hash_value

    tmp_dst = dst.with_name(dst.name + f".mcp_tmp_{uuid.uuid4().hex}")
    body = f"""
  Copy-Item -Path {ps_quote(remote_path)} -Destination {ps_quote(str(tmp_dst))} -FromSession $session -Force -ErrorAction Stop
  $item = Get-Item -LiteralPath {ps_quote(str(tmp_dst))} -ErrorAction Stop
  [pscustomobject]@{{ length = $item.Length }} | ConvertTo-Json -Compress
"""
    res = run_session_script(body)
    if not res["ok"]:
        tmp_dst.unlink(missing_ok=True)
        return res

    local_size = tmp_dst.stat().st_size if tmp_dst.exists() else -1
    if local_size != total:
        tmp_dst.unlink(missing_ok=True)
        return {
            "ok": False,
            "error": "local size mismatch",
            "remote_path": remote_path,
            "local_path": local_path,
            "remote_size": total,
            "local_size": local_size,
        }

    result: dict[str, Any] = {"ok": True, "remote_path": remote_path, "local_path": local_path, "bytes": total}
    if verify_hash:
        local_hash = sha256_local(tmp_dst)
        result["hash_ok"] = local_hash == remote_hash
        result["local_sha256"] = local_hash
        result["remote_sha256"] = remote_hash
        if not result["hash_ok"]:
            result["ok"] = False
            tmp_dst.unlink(missing_ok=True)
            return result

    if dst.exists():
        dst.unlink()
    tmp_dst.replace(dst)
    return result
