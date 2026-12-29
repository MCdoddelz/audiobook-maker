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
        $program, $rest = $what
        $rest = @($rest)  # one argument has to stay a list
        & $program @rest
        if ($LASTEXITCODE) { throw "This step failed: $(Split-Path -Leaf $program) $($rest[0..1] -join ' ')" }
    }

    # AMD has a separate PyTorch for each family of cards. Other AMD cards, and the graphics inside processors, are not used.
    $families = [ordered]@{
        "RX 90[78]0|AI PRO R9" = "gfx1201"
        "RX 90[56]0" = "gfx1200"
        "RX 7900|PRO W7[89]00" = "gfx1100"
        "RX 7700S|RX 7[3-6]\d0|PRO W7[56]00" = "gfx1102"
        "RX 7[78]00|PRO W7700" = "gfx1101"
        "RX 6850M|RX 6800[MS]|RX 67\d0" = "gfx1031"
        "RX 6[89]\d0|PRO W6800" = "gfx1030"
        "RX 66\d0|PRO W6600" = "gfx1032"
    }

    function Find-Card {
        $names = @($env:AUDIOBOOK_MAKER_CARD)  # for tests
        if (-not $names[0]) {
            if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
                $found = & nvidia-smi --query-gpu=name --format=csv,noheader | Select-Object -First 1
                if ($found -and -not $LASTEXITCODE) { return "nvidia", $found }
            }
            $names = @(Get-CimInstance Win32_VideoController | ForEach-Object { $_.Name })
        }
        foreach ($name in $names) {
            foreach ($family in $families.Keys) {
                if ($name -match $family) { return $families[$family], $name }
            }
        }
        return "cpu", $null
    }

    function Install($kind) {
        # Another PyTorch does not replace the one that is there, so start again when the card changed.
        $before = if (Test-Path "$root\kind.txt") { Get-Content "$root\kind.txt" } else { "cpu" }
        if (-not (Test-Path "$root\app\Scripts\python.exe") -or $before -ne $kind) {
            Run $uv, "venv", "--clear", "--managed-python", "--python", "3.12", "$root\app"
        }
        Set-Content -Encoding Ascii "$root\kind.txt" $kind
        $install = $uv, "pip", "install", "--refresh-package", "audiobook-maker", "--reinstall-package", "audiobook-maker"
        # PyTorch 2.16 removed a function the Kokoro library needs, so stay on 2.15.
        if ($kind -eq "cpu") {
            Run ($install + "--torch-backend=cpu", "torch<2.16", "audiobook-maker[speakers] @ $source")
        } elseif ($kind -eq "nvidia") {
            Run ($install + "--torch-backend=auto", "torch<2.16", "audiobook-maker[gpu,speakers] @ $source", $spacyModel)
        } else {
            # As on Linux: uv refuses one of AMD's packages, so use pip for it. Keep the version the same as in install.sh.
            Run $uv, "pip", "install", "pip"
            Run "$root\app\Scripts\python.exe", "-m", "pip", "install", "--index-url", "https://stable.repo.amd.com/rocm/whl-next/", "torch[device-$kind]==2.15.0+rocm10.2.0"
            Run ($install + "audiobook-maker[gpu,speakers] @ $source", $spacyModel)
        }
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
        Remove-Item $installer -ErrorAction SilentlyContinue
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

    $old = @{}
    foreach ($name in "UV_PYTHON_INSTALL_DIR", "UV_CACHE_DIR", "PIP_CACHE_DIR", "VIRTUAL_ENV") { $old[$name] = [Environment]::GetEnvironmentVariable($name) }

    # The graphics card decides which PyTorch is installed.
    $kind, $card = Find-Card
    $extra = $null
    try {
        $env:UV_PYTHON_INSTALL_DIR = "$root\python"
        $env:UV_CACHE_DIR = "$root\downloads"
        $env:PIP_CACHE_DIR = "$root\downloads\pip"
        $env:VIRTUAL_ENV = "$root\app"
        if ($kind -ne "cpu") {
            Write-Host "Found your $card. The first time, this downloads several GB, so it can take a while."
            try {
                Install $kind
                Write-Host "Testing the graphics card. The first time, this downloads the voice, about 350 MB..."
                if (-not $env:AUDIOBOOK_MAKER_CARD) { Run "$root\app\Scripts\audiobook-maker.exe", "--check", "--device", "gpu" }
            } catch {
                Write-Host $_
                Write-Host "The app cannot use your $card yet, so it is set up for the processor instead."
                $extra = "To try the graphics card again, first install its newest driver ($(if ($kind -eq "nvidia") { "nvidia.com/drivers" } else { "amd.com/support" })), restart the computer, and run this again."
                $kind = "cpu"
            }
        }
        if ($kind -eq "cpu") {
            Write-Host "Installing the app for the processor. The first time, this downloads about 500 MB."
            Install $kind
        }
        Write-Host "Testing the voice on the processor. The first time, this downloads the voice, about 350 MB..."
        Run "$root\app\Scripts\audiobook-maker.exe", "--check", "--device", "cpu"
    } finally {
        foreach ($name in $old.Keys) { [Environment]::SetEnvironmentVariable($name, $old[$name]) }
    }

    # Everything is installed now, so the downloads are only a second copy. When the graphics card could not be used,
    # they stay, because the next try needs them again.
    if (-not $extra) { Remove-Item "$root\downloads" -Recurse -Force -ErrorAction SilentlyContinue }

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
    if ($extra) { Write-Host $extra }
    if (-not $env:AUDIOBOOK_MAKER_SOURCE) { Start-Process $start }
}
