from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .config import Config, load_config
from .encoding import decode_bytes, make_result, ps_quote
from .security import check_command_allowed


def endpoint(cfg: Config | None = None) -> str:
    cfg = cfg or load_config()
    return f"{cfg.guest.scheme}://{cfg.guest.host}:{cfg.guest.port}{cfg.guest.path}"


def _powershell_exe() -> str:
    return os.environ.get("WINRM_MCP_POWERSHELL") or "powershell.exe"


def _authentication_value(cfg: Config) -> str:
    transport = cfg.guest.transport.lower()
    if transport in {"ntlm", "negotiate"}:
        return "Negotiate"
    if transport == "basic":
        return "Basic"
    if transport == "credssp":
        return "CredSSP"
    if transport == "kerberos":
        return "Kerberos"
    return "Default"


def _session_prelude(cfg: Config) -> str:
    auth = _authentication_value(cfg)
    skip_cert = cfg.guest.server_cert_validation.lower() == "ignore"
    option_parts = []
    if skip_cert:
        option_parts.extend(["-SkipCACheck", "-SkipCNCheck", "-SkipRevocationCheck"])
    option_text = " ".join(option_parts)
    session_option = f"$sessionOption = New-PSSessionOption {option_text}" if option_text else "$sessionOption = New-PSSessionOption"
    return f"""
$ErrorActionPreference = 'Stop'
$env:PSModulePath = 'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\Modules;C:\\Program Files\\WindowsPowerShell\\Modules'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::UTF8
$plainPassword = {ps_quote(cfg.guest.password or '')}
$securePassword = ConvertTo-SecureString $plainPassword -AsPlainText -Force
$credential = [System.Management.Automation.PSCredential]::new({ps_quote(cfg.guest.username)}, $securePassword)
{session_option}
$session = $null
$session = New-PSSession -ConnectionUri {ps_quote(endpoint(cfg))} -Authentication {auth} -Credential $credential -SessionOption $sessionOption -ErrorAction Stop
"""


def _run_local_powershell(script: str, timeout_sec: float | None = None) -> dict[str, Any]:
    timeout = timeout_sec if timeout_sec is not None else load_config().limits.command_timeout_sec
    script_path = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".ps1", delete=False) as tf:
            tf.write(script)
            script_path = tf.name
        cp = subprocess.run(
            [_powershell_exe(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script_path],
            capture_output=True,
            text=False,
            timeout=timeout,
        )
        return make_result(cp.returncode, cp.stdout, cp.stderr)
    except subprocess.TimeoutExpired as exc:
        return {
            "ok": False,
            "status_code": None,
            "stdout": decode_bytes(exc.stdout or b""),
            "stderr": f"PowerShell timed out after {timeout} seconds",
        }
    finally:
        if script_path:
            Path(script_path).unlink(missing_ok=True)


def run_session_script(script_body: str, timeout_sec: float | None = None) -> dict[str, Any]:
    cfg = load_config()
    script = (
        _session_prelude(cfg)
        + "\ntry {\n"
        + script_body
        + "\n} finally {\n"
        + "  if ($session) { Remove-PSSession -Session $session -ErrorAction SilentlyContinue }\n"
        + "}\n"
    )
    return _run_local_powershell(script, timeout_sec=timeout_sec)


def clear_session_cache() -> None:
    # The simplified backend opens a fresh PSSession per call.
    return None


def build_session(cfg: Config | None = None) -> dict[str, str]:
    cfg = cfg or load_config()
    return {"endpoint": endpoint(cfg), "authentication": _authentication_value(cfg)}


def get_session() -> dict[str, str]:
    return build_session()


def _run_remote_process(file_path: str, arguments: str = "", cwd: str | None = None, timeout_sec: float | None = None) -> dict[str, Any]:
    body = f"""
  $result = Invoke-Command -Session $session -ErrorAction Stop -ScriptBlock {{
    param($filePath, $arguments, $cwd)
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $filePath
    $psi.Arguments = $arguments
    if ($cwd) {{ $psi.WorkingDirectory = $cwd }}
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = $psi
    $null = $process.Start()
    # Drain stderr concurrently: reading stdout to the end first deadlocks once the child fills the stderr pipe
    # (e.g. progress records serialized as CLIXML), and the call then hangs until the command timeout.
    $stderrTask = $process.StandardError.ReadToEndAsync()
    $stdout = $process.StandardOutput.ReadToEnd()
    $process.WaitForExit()
    $stderr = $stderrTask.Result
    [pscustomobject]@{{
      status_code = $process.ExitCode
      stdout = $stdout
      stderr = $stderr
    }} | ConvertTo-Json -Compress
  }} -ArgumentList {ps_quote(file_path)}, {ps_quote(arguments)}, {ps_quote(cwd or '')}
  $result
"""
    res = run_session_script(body, timeout_sec=timeout_sec)
    if not res["ok"]:
        return res
    try:
        payload = json.loads(res["stdout"].strip().splitlines()[-1])
    except Exception:
        return res
    return {
        "status_code": int(payload.get("status_code", 1)),
        "stdout": payload.get("stdout", ""),
        "stderr": payload.get("stderr", ""),
        "ok": int(payload.get("status_code", 1)) == 0,
    }


def run_ps_raw(script: str) -> dict:
    check_command_allowed(script)
    encoded = script.encode("utf-16-le")
    import base64

    arg = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand " + base64.b64encode(encoded).decode("ascii")
    return _run_remote_process("powershell.exe", arg)


def run_cmd_raw(command: str) -> dict:
    check_command_allowed(command)
    arg = f'/d /s /c "{command}"'
    return _run_remote_process("cmd.exe", arg)
