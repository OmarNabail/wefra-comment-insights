# Starts Docker inside WSL2 Ubuntu (old WSL has no systemd, so run this after every reboot),
# then starts the Postgres container from this repo.
$repo = (Resolve-Path "$PSScriptRoot\..").Path
$wslRepo = "/mnt/" + $repo.Substring(0,1).ToLower() + $repo.Substring(2).Replace('\','/')
wsl -d Ubuntu -u root service docker start
wsl -d Ubuntu -u root -- docker compose -f "$wslRepo/docker-compose.yml" up -d --wait db
