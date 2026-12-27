# Install or update Audiobook Maker on Windows 10 or 11. Paste this in PowerShell:
#   irm https://raw.githubusercontent.com/MCdoddelz/audiobook-maker/main/windows-setup.ps1 | iex
# Everything goes in one folder of your own account. Run it again to update; your books and settings stay.
& {
    $ErrorActionPreference = "Stop"
    $ProgressPreference = "SilentlyContinue"  # downloads are many times slower with a progress bar
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

    $source = if ($env:AUDIOBOOK_MAKER_SOURCE) { $env:AUDIOBOOK_MAKER_SOURCE }  # for tests
              else { "https://github.com/MCdoddelz/audiobook-maker/archive/refs/heads/main.zip" }
    $root = "$env:LOCALAPPDATA\Programs\Audiobook Maker"
    $spacyModel = "https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl"

    function Run($what) {
        # Not named $args: PowerShell keeps that for itself.
        $program, $rest = $what
        & $program @rest
        if ($LASTEXITCODE) { throw "This step failed: $(Split-Path -Leaf $program) $($rest[0..1] -join ' ')" }
    }

    if (-not [Environment]::Is64BitProcess -or $env:PROCESSOR_ARCHITECTURE -ne "AMD64") {
        throw "This needs 64-bit Windows on an Intel or AMD processor, and the normal PowerShell (not the one marked x86)."
    }
    $running = Get-Process -Name "audiobook-maker" -ErrorAction SilentlyContinue
    if ($running) { throw "Audiobook Maker is running. Close its window first, then run this again." }
    New-Item -ItemType Directory -Force $root | Out-Null

    # Microsoft's C++ library. Most computers have it already, because many programs and games bring it along.
    $system = [Environment]::SystemDirectory
    if (-not ((Test-Path "$system\msvcp140_1.dll") -and (Test-Path "$system\vcruntime140_1.dll"))) {
        Write-Host "Installing Microsoft's C++ library. Windows asks for permission."
        $installer = "$env:TEMP\vc_redist.x64.exe"
        Invoke-WebRequest -UseBasicParsing "https://aka.ms/vs/17/release/vc_redist.x64.exe" -OutFile $installer
        $done = Start-Process $installer "/install", "/passive", "/norestart" -Verb RunAs -Wait -PassThru
        if ($done.ExitCode -notin 0, 1638, 3010) { throw "Microsoft's C++ library could not be installed (code $($done.ExitCode))." }
    }

    # uv installs Python and the packages the app needs, all inside the app's folder.
    $uv = "$root\uv\uv.exe"
    if (-not (Test-Path $uv)) {
        Write-Host "Downloading the installer of Python packages (uv)..."
        $zip = "$root\uv.zip"
        Invoke-WebRequest -UseBasicParsing "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip" -OutFile $zip
        Expand-Archive $zip "$root\uv" -Force
        Remove-Item $zip
    }

    $card = $null
    if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
        $card = & nvidia-smi --query-gpu=name --format=csv,noheader | Select-Object -First 1
        if ($LASTEXITCODE) { $card = $null }
    }

    $old = @{}
    foreach ($name in "UV_PYTHON_INSTALL_DIR", "UV_CACHE_DIR", "VIRTUAL_ENV") { $old[$name] = [Environment]::GetEnvironmentVariable($name) }
    try {
        $env:UV_PYTHON_INSTALL_DIR = "$root\python"
        $env:UV_CACHE_DIR = "$root\downloads"
        $env:VIRTUAL_ENV = "$root\app"
        if (-not (Test-Path "$root\app\Scripts\python.exe")) { Run $uv, "venv", "--managed-python", "--python", "3.12", "$root\app" }
        $install = $uv, "pip", "install", "--refresh-package", "audiobook-maker", "--reinstall-package", "audiobook-maker"
        # PyTorch 2.16 removed a function the Kokoro library needs, so stay on 2.15.
        if ($card) {
            Write-Host "Installing the app for your $card. The first time, this downloads several GB."
            Run ($install + "--torch-backend=auto", "torch<2.16", "audiobook-maker[gpu,speakers] @ $source", $spacyModel)
        } else {
            Write-Host "Installing the app for the processor. The first time, this downloads about 500 MB."
            Run ($install + "--torch-backend=cpu", "torch<2.16", "audiobook-maker[speakers] @ $source")
        }
    } finally {
        foreach ($name in $old.Keys) { [Environment]::SetEnvironmentVariable($name, $old[$name]) }
    }

    Write-Host "Testing the voice. The first time, this downloads the voice, about 350 MB..."
    $check = "$root\app\Scripts\audiobook-maker.exe", "--check"
    if (-not $card) { $check += "--device", "cpu" }
    Run $check

    # The window stays open when something goes wrong, so that you can read why.
    $start = "$root\Audiobook Maker.cmd"
    Set-Content -Encoding Ascii $start "@echo off", "title Audiobook Maker", '"%~dp0app\Scripts\audiobook-maker.exe" %*', "if errorlevel 1 pause"
    $shell = New-Object -ComObject WScript.Shell
    foreach ($place in "Desktop", "Programs") {  # Programs is the Start menu
        $folder = [Environment]::GetFolderPath($place)
        if (-not $folder) { continue }
        $shortcut = $shell.CreateShortcut("$folder\Audiobook Maker.lnk")
        $shortcut.TargetPath = $start
        $shortcut.WorkingDirectory = $root
        $shortcut.IconLocation = "$root\app\Lib\site-packages\audiobook_maker\static\icon.ico"
        $shortcut.Save()
    }
    Write-Host ""
    Write-Host "Done. Start the app with Audiobook Maker on your desktop or in the Start menu."
    if (-not $env:AUDIOBOOK_MAKER_SOURCE) { Start-Process $start }
}
