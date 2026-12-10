$ErrorActionPreference = 'Stop'
$repository = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path

$ignored = @(
    '.env', 'backend/.env.external', 'certs/tls.key', 'certs/private.pem',
    'backend/hermes-profile/state.db', 'backend/hermes-profile/state.db-wal',
    'backend/hermes-profile/memories/MEMORY.md', 'backend/hermes-profile/memories/USER.md',
    'backend/app/logs/session.log', 'backup/registry.sql', 'backups/profile.tar.gz',
    'exports/applicants.csv', 'frontend/public/screenshots/chat.png'
)
$trackedInputs = @(
    '.env.example', 'certs/mai-api-ca-chain.pem',
    'backend/fixtures/synthetic_ege_registry.json', 'scripts/fixtures/synthetic_applications.sql'
)
foreach ($path in ($ignored + $trackedInputs)) {
    git -C $repository check-ignore --quiet --no-index -- $path
    $expected = if ($path -in $ignored) { 0 } else { 1 }
    if ($LASTEXITCODE -ne $expected) { throw "Unexpected Git ignore result for $path" }
}
Write-Output "Git: $($ignored.Count) exclusions and $($trackedInputs.Count) allowed inputs verified"

$cases = @(
    @{
        Name = 'backend'
        Keep = @(
            'pyproject.toml', 'alembic.ini', 'app/routers/chat.py',
            'alembic/versions/synthetic.py', 'fixtures/synthetic_ege_registry.json',
            'hermes-profile/SOUL.md', 'hermes-profile/config.yaml',
            'hermes-profile/plugins/model-providers/custom/__init__.py'
        )
        Reject = @(
            '.env', 'app/.env', 'app/private.key', 'app/logs/session.log',
            'app/exports/records.csv', 'app/data/local.py', 'hermes-profile/state.db',
            'hermes-profile/state.db-wal', 'hermes-profile/memories/MEMORY.md',
            'hermes-profile/memories/USER.md', 'hermes-profile/backups/profile.tar.gz',
            'hermes-profile/plugins/model-providers/custom/private.pem', 'fixtures/backup.sql'
        )
    },
    @{
        Name = 'frontend'
        Keep = @(
            'package.json', 'package-lock.json', 'src/App.tsx', 'src/styles.css',
            'src/assets/mai-icons.ttf', 'public/cabin-cutaway.webp',
            'public/licenses/manrope.txt', 'nginx/local-listener.conf'
        )
        Reject = @(
            '.env.local', 'src/.env', 'src/private.pem', 'src/uisession.log',
            'src/backups/record.ts', 'public/.env', 'public/state.sqlite',
            'public/raw-chat.json', 'public/records.csv', 'public/backup.sql',
            'public/screenshot-chat.png', 'public/profile.tar.gz', 'public/private.key'
        )
    }
)

$scratchParent = (New-Item -ItemType Directory -Force -Path (Join-Path $repository 'tmp')).FullName
if ((Get-Item -LiteralPath $scratchParent).Attributes -band [IO.FileAttributes]::ReparsePoint) {
    throw 'The test scratch parent must be an ordinary local directory'
}
$scratch = (New-Item -ItemType Directory -Path (Join-Path $scratchParent "publication-$([guid]::NewGuid())")).FullName
try {
    foreach ($case in $cases) {
        $context = (New-Item -ItemType Directory -Path (Join-Path $scratch $case.Name)).FullName
        $rules = Join-Path $repository "$($case.Name)/.dockerignore"
        Copy-Item -LiteralPath $rules -Destination (Join-Path $context '.dockerignore')
        foreach ($marker in ($case.Keep + $case.Reject)) {
            $file = Join-Path $context $marker
            New-Item -ItemType Directory -Force -Path (Split-Path -Parent $file) | Out-Null
            Set-Content -LiteralPath $file -Value 'SYNTHETIC_PUBLICATION_TEST_MARKER'
        }
        $output = Join-Path $scratch "$($case.Name)-result"
        "FROM scratch`nCOPY . /probe/" |
            docker build --quiet -f - --output "type=local,dest=$output" $context
        if ($LASTEXITCODE -ne 0) { throw "Docker build context probe failed for $($case.Name)" }
        foreach ($marker in ($case.Keep + $case.Reject)) {
            $included = Test-Path -LiteralPath (Join-Path $output "probe/$marker") -PathType Leaf
            if ($included -ne ($marker -in $case.Keep)) {
                throw "Unexpected Docker context result in $($case.Name) for $marker"
            }
        }
        Write-Output "$($case.Name): $($case.Reject.Count) exclusions and $($case.Keep.Count) allowed inputs verified"
    }
} finally {
    $resolved = (Resolve-Path -LiteralPath $scratch).Path
    if ((Split-Path -Parent $resolved) -ne $scratchParent -or (Split-Path -Leaf $resolved) -notlike 'publication-*') {
        throw 'Unexpected scratch directory'
    }
    Remove-Item -LiteralPath $resolved -Recurse -Force
}
