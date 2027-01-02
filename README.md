# WinRM-MCP

`winrm-mcp` is an MCP (Model Context Protocol) server for controlling a Windows guest VM from a Windows host over WinRM.

It is called from Codex or an MCP client and is used to copy files to the guest VM, run PowerShell/CMD commands, launch analysis target programs, and automate KDNET kernel-debugging preparation.

The current implementation uses a simple design based directly on the host PowerShell `New-PSSession`, `Invoke-Command`, and `Copy-Item -ToSession/-FromSession`.

## Features

This project provides the following capabilities.

- Run PowerShell scripts on the guest VM
- Run CMD commands on the guest VM
- Copy files from host to guest
- Copy files from guest to host
- SHA256-based file integrity verification
- `test_file_copy()` tool for validating file copy
- Run executables or scripts on the guest
- Logical shell session that preserves the current directory
- Sysinternals-based analysis convenience tools
- litecov spawn and attach helpers
- coverage file download helper
- build file upload helper
- Reboot the guest VM
- KDNET configuration automation
- State file creation for integration with KD-MCP

## Architecture

WinRM-MCP is not a program that runs inside the guest VM.

WinRM-MCP runs on the Windows host, and the Windows guest receives requests through its WinRM service.

```text
Host Windows
  ├─ Claude Code / Codex CLI / MCP Client
  ├─ winrm-mcp
  ├─ kd-mcp
  └─ kd.exe / WinDbg

Guest Windows VM
  ├─ WinRM Service
  ├─ Analysis Target
  └─ KDNET Target Configuration
```

In other words, the guest must enable the WinRM service, and the host must run this MCP server.

## Requirements

The host needs the following.

- Windows 10/11 or Windows Server
- Python 3.10 or later
- Claude Code, Codex CLI, or an MCP client
- Network connectivity to the guest WinRM endpoint

The guest needs the following.

- Windows 10/11 or Windows Server
- An administrator account
- WinRM service enabled
- Firewall rules that allow access from the host

If you also use KDNET, the guest must support Windows network kernel debugging.

## Enable WinRM on Guest

Open an administrator PowerShell on the guest VM and run the following.

```powershell
Enable-PSRemoting -Force
```

If the network profile is Public, the WinRM firewall exception may fail. In that case, change the network profile to Private on the guest and run it again.

```powershell
Get-NetConnectionProfile
Set-NetConnectionProfile -NetworkCategory Private
Enable-PSRemoting -Force
```

Verify the connection from the host.

```powershell
Test-WSMan <guest-ip>
```

If it works, WSMan response information is printed.

## Install

On the Windows host, clone the repository and install.

```powershell
git clone https://github.com/uzhaoy/winrm-mcp.git
cd winrm-mcp
.\scripts\install.ps1
```

After installation, copy `examples/config.yaml` to create your real config file.

```powershell
Copy-Item .\examples\config.yaml .\config.yaml
```

## Configuration

`config.yaml` contains the WinRM connection info, output limits, reconnection wait policy, analysis tool paths, and KDNET settings.

An example is as follows.

```yaml
guest:
  host: "192.0.2.10"
  username: "Administrator"
  password: null
  transport: "ntlm"
  scheme: "http"
  port: 5985
  server_cert_validation: "ignore"
  operation_timeout_sec: 60
  read_timeout_sec: 90
  allow_unencrypted: true
  path: "/wsman"

limits:
  max_stdout_chars: 200000
  copy_chunk_bytes: 2048
  command_timeout_sec: 300

recovery:
  reconnect_timeout_sec: 300
  reconnect_interval_sec: 5
  reconnect_settle_sec: 10
  reboot_offline_timeout_sec: 60

analysis:
  sysinternals_dir: "C:\\Tools\\SysinternalsSuite"
  litecov_path: "C:\\Tools\\covcheck\\litecov.exe"
  coverage_file: "C:\\Tools\\covcheck\\sym_cov.txt"
  build_files_dir: "C:\\Tools\\build_files"

kdnet:
  host_ip: "169.254.0.1"   # host Default Switch (APIPA) address; changes on host reboot
  port: 50500
  key: "9.8.7.6"
  state_file: "C:\\mcp-state\\kd-session.json"
  bcdedit_path: "bcdedit.exe"
```

Because the current implementation is based on `Copy-Item -ToSession/-FromSession`, `copy_chunk_bytes` is a legacy compatibility field and is not used on the actual transfer path.

It is simpler than the previous manual chunk-append approach and is generally faster for large file transfers too.

The `recovery` settings decide how long to wait for WinRM to come back after a reboot or after releasing a KD break.

- `reconnect_timeout_sec`: maximum wait for WinRM reconnection
- `reconnect_interval_sec`: retry interval
- `reconnect_settle_sec`: extra settle wait right after connecting
- `reboot_offline_timeout_sec`: maximum time to observe the WinRM-down state after a reboot

The `analysis` settings define the guest paths used by the Sysinternals/litecov helpers from the existing analysis environment.

- `sysinternals_dir`: the directory containing `pslist.exe`, `Listdlls.exe`, `PsInfo.exe`
- `litecov_path`: the `litecov.exe` path to run on the guest
- `coverage_file`: the guest coverage file that `download_coverage` fetches
- `build_files_dir`: the guest directory that `upload_build_file` uploads to

It is recommended to supply the password via an environment variable rather than storing it directly in `config.yaml`.

```powershell
$env:WINRM_PASSWORD = "guest-admin-password"
$env:WINRM_MCP_CONFIG = "C:\\tools\\winrm-mcp\\config.yaml"
```

## MCP Client Setup

This MCP server runs as a local stdio-based MCP server.

The examples below assume the repository is installed at `C:\tools\winrm-mcp`. Adjust the paths to your actual location.

### Claude Code

To register it per project in Claude Code, run the following from the project root.

```powershell
claude mcp add winrm `
  --env WINRM_MCP_CONFIG="C:\tools\winrm-mcp\config.yaml" `
  --env WINRM_PASSWORD="guest-admin-password" `
  -- "C:\tools\winrm-mcp\.venv\Scripts\winrm-mcp.exe"
```

To register it in your user-wide configuration, use Claude Code's MCP scope option to add it at user scope.

```powershell
claude mcp add winrm `
  --scope user `
  --env WINRM_MCP_CONFIG="C:\tools\winrm-mcp\config.yaml" `
  --env WINRM_PASSWORD="guest-admin-password" `
  -- "C:\tools\winrm-mcp\.venv\Scripts\winrm-mcp.exe"
```

If you configure `.mcp.json` manually, you can write it like this.

```json
{
  "mcpServers": {
    "winrm": {
      "command": "C:\\tools\\winrm-mcp\\.venv\\Scripts\\winrm-mcp.exe",
      "env": {
        "WINRM_MCP_CONFIG": "C:\\tools\\winrm-mcp\\config.yaml",
        "WINRM_PASSWORD": "guest-admin-password"
      }
    }
  }
}
```

After registering, restart Claude Code or refresh the MCP server list, then call `winrm.health_check` to verify the connection.

### Codex CLI

In Codex CLI, add the MCP server to your user configuration file.

An example location on Windows is as follows.

```text
%USERPROFILE%\.codex\config.toml
```

Add the following entry.

```toml
[mcp_servers.winrm]
command = "C:\\tools\\winrm-mcp\\.venv\\Scripts\\winrm-mcp.exe"
env = { WINRM_MCP_CONFIG = "C:\\tools\\winrm-mcp\\config.yaml", WINRM_PASSWORD = "guest-admin-password" }
```

After restarting Codex CLI, check that the `winrm` server appears in the MCP tool list.

Verify the WinRM connection by calling the following tool first.

```text
winrm.health_check
```

### Using WinRM-MCP and KD-MCP Together

If you use both WinRM-MCP and KD-MCP, register both MCP servers in Claude Code or Codex CLI.

WinRM-MCP handles guest file copy, command execution, and KDNET configuration, while KD-MCP handles the `kd.exe` connection and kernel debugger command execution.

### Multiple VMs (multiple instances)

One winrm-mcp instance is pinned to a single guest via one `config.yaml` (or the file that `WINRM_MCP_CONFIG` points to). To work with multiple VMs at once, register **a separate instance per VM** and pin each instance to a different config file.

```json
{
  "mcpServers": {
    "winrm-vm1": {
      "command": "C:\\tools\\winrm-mcp\\.venv\\Scripts\\winrm-mcp.exe",
      "env": { "WINRM_MCP_CONFIG": "C:\\tools\\winrm-mcp\\config-vm1.yaml" }
    },
    "winrm-vm2": {
      "command": "C:\\tools\\winrm-mcp\\.venv\\Scripts\\winrm-mcp.exe",
      "env": { "WINRM_MCP_CONFIG": "C:\\tools\\winrm-mcp\\config-vm2.yaml" }
    }
  }
}
```

Each instance runs as a separate process and does not interfere with the others. Temporary scripts and copy temp files use a unique name per call, shell session state lives only inside the process, and the KDNET state file is separated per VM via the config's `kdnet.state_file` path (for example, `kd-session-vm1.json`). You can also attach an administrator and a non-administrator account to the same VM as separate instances and use them concurrently (it is normal for `configure_kdnet` on a non-administrator account to fail due to insufficient bcdedit privileges).

## Tools

### health_check

Reads the config file and checks whether WinRM can connect to the guest VM.

Internally it queries the PowerShell version, user name, and host name.

### run_ps

Runs a PowerShell script on the guest VM.

An example is as follows.

```powershell
Get-ComputerInfo | Select-Object WindowsProductName, WindowsVersion
```

### run_cmd

Runs a `cmd.exe /c` command on the guest VM.

An example is as follows.

```cmd
whoami && hostname
```

### open_shell / session_run / close_shell

Provides a logical shell session that fits the MCP request/response model.

It is not a fully interactive terminal, but it can run multiple commands sequentially while preserving the current directory.

### copy_to_guest

Copies a host file to the guest VM.

The file is split into Base64 chunks and transferred over WinRM. After copying, if `verify_hash=true`, it compares the SHA256 hashes of the local and remote files.

An example of a successful result is as follows.

```json
{
  "ok": true,
  "hash_ok": true
}
```

If `hash_ok` is `false`, the file may be corrupted, so it is best not to run it.

### test_file_copy

A test tool that validates the file copy feature.

It creates a 32KB temporary file, copies it to the guest, verifies SHA256, and deletes the temp file.

An example of a successful result is as follows.

```json
{
  "ok": true,
  "hash_ok": true
}
```

### copy_from_guest

Copies a file from the guest VM to the host.

This feature also uses the `copy_chunk_bytes` setting to read the file in chunks.

### start_process

Starts an executable or script on the guest VM.

If `wait=true`, it waits for the process to exit and returns the ExitCode when possible.

### get_processes / get_dlls / get_system_info / run_sysinternals

Sysinternals-based analysis helper tools.

`analysis.sysinternals_dir` must be set.

### find_processes_by_dll / list_dlls_of_process / check_process / is_litecov_running / file_exists

Helpers frequently needed during analysis.

- `find_processes_by_dll`: find processes that loaded a specific DLL
- `list_dlls_of_process`: list the DLLs of a specific process
- `check_process`: check whether a process exists and its PID
- `is_litecov_running`: check whether litecov is running
- `file_exists`: check whether a guest path exists and its basic metadata

### litecov_spawn / litecov_attach

Launches `litecov.exe` as a new process or attaches it to an existing PID.

`analysis.litecov_path` must be set.

### download_coverage / upload_build_file

Helpers for transferring analysis artifacts.

- `download_coverage`: download `analysis.coverage_file` to the host
- `upload_build_file`: upload a local build file to the guest under `analysis.build_files_dir` with a unique name

### reboot

Reboots the guest VM over WinRM.

The WinRM connection may drop briefly after the reboot.

Since it only sends the reboot request, use `reboot_and_wait` if you want to wait until booting actually finishes.

### wait_for_winrm

Polls until WinRM responds again after the guest reboots or returns from a KD break.

Each attempt creates a new WinRM session so it does not reuse a stale connection.

### reboot_and_wait

Requests a guest reboot, observes WinRM dropping once, and waits until it responds again after boot.

Even if an exception occurs because the connection drops during the reboot, it treats it as an expected disconnect and proceeds to the reconnection stage.

### query_debug_settings

Queries the current boot debugging settings on the guest VM.

Internally it runs `bcdedit /enum {current}` and `bcdedit /dbgsettings`.

### configure_kdnet

Applies KDNET kernel debugging settings on the guest VM.

On success it creates the `state_file` on the host. KD-MCP's `start_from_state` reads this file and uses it to connect the kernel debugger.

## KD-MCP Workflow

A typical order when using WinRM-MCP and KD-MCP together is as follows.

```text
1. winrm-mcp: configure_kdnet
2. winrm-mcp: reboot_and_wait
3. kd-mcp: start_from_state
4. kd-mcp: kd_command
5. if KD is at a break, kd-mcp: resume_for_winrm
6. winrm-mcp: wait_for_winrm
```

The two repositories must use the same `state_file`, `port`, and `key` values.

## Troubleshooting

### WinRM connection fails

Check the guest WinRM connection from the host with the following command.

```powershell
Test-WSMan <guest-ip>
```

If the guest network is Public, the firewall exception may not apply.

If the guest is rebooting or has just come out of a KD break, it is better to call `wait_for_winrm` or `reboot_and_wait` first.

### File hash mismatch

If the host and guest SHA256 differ after a file copy, it was corrupted during the copy.

In that case, check the following.

- the `hash_ok` in the `copy_to_guest` result
- host/guest file sizes
- the `copy_chunk_bytes` setting
- whether the MCP server was restarted

If the copy result is not `hash_ok=true`, it is best not to run the file.

### Guest loses network after enabling KDNET

On a Hyper-V Gen2 + Windows Server 2025 guest, enabling KDNET on a single NIC makes the guest OS lose that NIC and WinRM drops. To split a KDNET-only NIC and a WinRM NIC, apply all four conditions under "Lab VM configuration notes" below.

### Executable is not valid for this OS platform

This can happen when the executable is corrupted or is a format that does not match the current OS.

First compare the SHA256 of the host file and the guest file.

```powershell
Get-FileHash .\target.exe -Algorithm SHA256
```

## Lab VM configuration notes

To use a split "KDNET-only NIC + WinRM NIC" setup on a Hyper-V Gen2 + Windows Server 2025 guest, you must satisfy **all** four of the following. If any one is missing, KDNET will grab the WinRM NIC or the connection will not come up.

1. **Create the Default Switch NIC first.** VMBus synthetic NICs do not expose busparams, so KDNET cannot be pinned to a specific NIC. Adding the KDNET-only NIC (Default Switch) first, so its MAC is smaller, steers KDNET's automatic selection to that NIC.
2. **Do not put a default gateway on the management (WinRM) NIC.** Give the WinRM NIC a static IP only and remove the default gateway (0.0.0.0/0). (Doing this alone without step 1 still fails — the two must be applied together.)
3. **Allow the KDNET port inbound on the host firewall.** The host's `vEthernet (Default Switch)` is usually on the Public profile, so inbound is blocked by default. Add a rule allowing the target KDNET port (UDP) from remote `169.254.0.0/16`. Without the rule, even if the NIC is selected correctly the kernel debugger stalls at "Waiting to reconnect".
4. **Resume KD before using WinRM on the same VM.** If KD is at a break, the guest kernel/network stalls and WinRM is unresponsive. Resume execution first with KD-MCP's `resume_for_winrm` (or `continue_go`), confirm reconnection with `wait_for_winrm`, and then proceed with WinRM work.

Additional notes: to enable KDNET you must turn off guest Secure Boot (`bcdedit /dbgsettings net` is blocked by the Secure Boot policy). If the KDNET `host_ip` is the host's Default Switch (APIPA) address, it changes on every host reboot, so check the current value before `configure_kdnet`.

## Security Notes

This project targets lab VMs, vulnerability analysis environments, and kernel debugging environments.

It is best not to expose WinRM to an untrusted network.

Where possible, use the following.

- WinRM over HTTPS
- password environment variable
- firewall access restrictions
- review before running commands
- `allowed_command_prefixes` setting in shared environments

## License

MIT License
