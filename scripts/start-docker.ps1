# Starts Docker inside WSL2 Ubuntu (old WSL has no systemd, so run this after every reboot),
# then starts the Postgres container from this repo.
$repo = (Resolve-Path "$PSScriptRoot\..").Path
$wslRepo = "/mnt/" + $repo.Substring(0,1).ToLower() + $repo.Substring(2).Replace('\','/')
wsl -d Ubuntu -u root service docker start
# 'service docker start' returns before Docker accepts connections: wait for it (max 30 s).
$ready = $false
for ($i = 0; $i -lt 30; $i++) {
    wsl -d Ubuntu -u root -- docker info *> $null
    if ($LASTEXITCODE -eq 0) { $ready = $true; break }
    Start-Sleep -Seconds 1
}
if (-not $ready) { Write-Error "Docker did not start within 30 seconds."; exit 1 }
wsl -d Ubuntu -u root -- docker compose -f "$wslRepo/docker-compose.yml" up -d --wait db
