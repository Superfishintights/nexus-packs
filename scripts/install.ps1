# Run from an extracted source archive in a normal Windows PowerShell session.
[CmdletBinding()]
param(
    [Parameter(Mandatory, Position = 0)]
    [ValidateNotNullOrEmpty()]
    [string] $InstallDir,
    [string] $Python
)

$ErrorActionPreference = 'Stop'
$SourceDir = Split-Path -Parent $PSScriptRoot
if (!(Test-Path -LiteralPath "$SourceDir\pyproject.toml" -PathType Leaf) -or
    !(Test-Path -LiteralPath "$SourceDir\src\nexus_packs\__init__.py" -PathType Leaf)) {
    throw 'Extract the complete Nexus Packs source archive first.'
}

$LauncherArgs = @()
if (!$Python) {
    if (Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue) {
        $Python = 'py.exe'
        $LauncherArgs = @('-3')
    } else {
        $Python = 'python.exe'
    }
}
& $Python @LauncherArgs -I -c 'import sys; sys.exit(sys.version_info < (3, 11))'
if ($LASTEXITCODE -ne 0) {
    throw 'Choose Python 3.11 or newer with -Python C:\path\to\python.exe.'
}

$Target = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($InstallDir)
if ($Target -match '[;\x00-\x1f\u2018-\u201b]|\$\{') {
    throw 'Choose a simple path without variables, semicolons, typographic quotes or control characters.'
}
if (Test-Path -LiteralPath $Target) {
    throw 'Choose a new directory. The installation directory already exists.'
}
# mkdir fails if another process creates the target or the parent does not exist.
& $Python @LauncherArgs -I -c 'import pathlib, sys; pathlib.Path(sys.argv[1]).mkdir()' $Target
if ($LASTEXITCODE -ne 0) {
    throw 'Cannot create the installation directory. Check its parent and permissions.'
}

$OldTemp, $OldTmp, $OldTmpDir, $OldPipConfig = $env:TEMP, $env:TMP, $env:TMPDIR, $env:PIP_CONFIG_FILE
$OldNoCache, $OldNoCheck = $env:PIP_NO_CACHE_DIR, $env:PIP_DISABLE_PIP_VERSION_CHECK
try {
    $env:TEMP = $Target
    $env:TMP = $Target
    $env:TMPDIR = $Target
    $env:PIP_CONFIG_FILE = 'nul'
    # Apply the same options to subprocesses that install build dependencies.
    $env:PIP_NO_CACHE_DIR = '1'
    $env:PIP_DISABLE_PIP_VERSION_CHECK = '1'
    & $Python @LauncherArgs -I -m venv $Target
    if ($LASTEXITCODE -ne 0) { throw 'Python could not create the virtual environment.' }
    & "$Target\Scripts\python.exe" -I -m pip --isolated --require-virtualenv --no-cache-dir `
        --disable-pip-version-check install --no-input $SourceDir
    if ($LASTEXITCODE -ne 0) { throw 'pip could not install Nexus Packs.' }
} finally {
    $env:TEMP = $OldTemp
    $env:TMP = $OldTmp
    $env:TMPDIR = $OldTmpDir
    $env:PIP_CONFIG_FILE = $OldPipConfig
    $env:PIP_NO_CACHE_DIR = $OldNoCache
    $env:PIP_DISABLE_PIP_VERSION_CHECK = $OldNoCheck
}

$Executable = (Join-Path $Target 'Scripts\nexus-packs.exe').Replace("'", "''")
Write-Output 'Next, run these commands to initialise a new home and preview the client settings.'
$Command = "& '$Executable' " + '--home "$HOME\.nexus-packs"'
Write-Output "$Command init"
Write-Output "$Command connect generic"
