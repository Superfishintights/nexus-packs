# Install on Windows

Use a normal PowerShell session and [Python for Windows](https://docs.python.org/3/using/windows.html)
3.11 or newer. Download and extract a
[Nexus Packs source archive](https://github.com/Superfishintights/nexus-packs/releases).
Open PowerShell in the extracted folder that contains `pyproject.toml`.
You need internet access for pip to download the dependencies.

## Install in a new folder

```powershell
$install = Join-Path $HOME 'nexus-packs-venv'
.\scripts\install.ps1 -InstallDir $install
```

The script looks for `py.exe -3`, then `python.exe` if the launcher is absent.
To select a specific interpreter, add `-Python 'C:\Path To Python\python.exe'`
to the install command. The parent directory must exist. The installer stops
if the target already exists. It leaves your PowerShell profile, execution
policy, PATH and MCP settings unchanged.

If your organisation blocks scripts, you can use Python directly where
permitted. Keep the same `$install` variable and choose an unused directory.
Use `python` in place of `py -3` if you have no launcher.

```powershell
if (Test-Path -LiteralPath $install) { throw 'Choose an unused folder.' }
py -3 -m venv $install
if ($LASTEXITCODE -ne 0) { throw 'Python could not create the environment.' }
& "$install\Scripts\python.exe" -I -m pip --isolated --require-virtualenv install .
if ($LASTEXITCODE -ne 0) { throw 'Installation failed.' }
```

You can run the installed executable by its full path without
[activating the virtual environment](https://docs.python.org/3/library/venv.html).

## Create your local home and preview the settings

```powershell
$np = "$install\Scripts\nexus-packs.exe"
$data = Join-Path $HOME '.nexus-packs'
& $np --home $data init
& $np --home $data connect claude-desktop
```

`&` runs the path stored in `$np`. PowerShell passes a path with spaces as one
argument. `connect` prints a preview. It leaves your client unchanged. Copy the
fragment into your editor. Save JSON or TOML as UTF-8. Windows line endings
(CRLF) are fine. Avoid redirecting output over an existing configuration file.
Keep the double backslashes in JSON. In a form that asks for the executable path, use
the Windows path with single backslashes and no surrounding quotes.

For Claude Desktop, open **Settings > Developer > Edit Config** and merge the
new entry into `mcpServers`. Quit and restart the app. For another client,
replace `claude-desktop` with the matching name in the
[client guide](clients.md#choose-your-client). Use the
[demo check](clients.md#check-the-connection) to confirm that a tool works.

## Use two separate homes

```powershell
$second = Join-Path $HOME 'Nexus Sandbox'
& $np --home $second init
& $np --home $second connect codex --name 'sandbox' --profile 'local'
```

A profile name such as `'local'` starts with a lowercase letter and can
contain lowercase letters, digits and hyphens, up to 48 characters. Quotes
group a path that contains spaces. They do not add spaces to a profile name.

Keep the data folders separate from the installation folder so you can
replace the Python environment without losing your settings. In a new
PowerShell session, set `$install`, `$np` and `$data` again. If your client
runs inside WSL, follow the [Linux setup](clients.md#install-and-initialise)
inside that environment.
