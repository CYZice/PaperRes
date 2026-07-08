param(
    [string]$PdfPath = "C:\Users\Lenovo\Desktop\10-NN-Non-flammable-Electrolyte-Enables-Li-Metal-Batteries-with-Aggressive-Cathode-Chemistries.pdf",
    [string]$ApiBaseUrl = "http://127.0.0.1:8000",
    [switch]$StartServer,
    [int]$Port = 8000,
    [int]$ParsePollSeconds = 10,
    [int]$ParseMaxPolls = 60,
    [string[]]$Queries = @(
        "non-flammable electrolyte lithium metal batteries",
        "aggressive cathode chemistries",
        "what electrolyte enables lithium metal batteries"
    )
)

$ErrorActionPreference = "Stop"

function Require-Env {
    param([string]$Name)
    if (-not [Environment]::GetEnvironmentVariable($Name, "Process")) {
        throw "Missing required environment variable: $Name"
    }
}

function Invoke-JsonPost {
    param(
        [string]$Uri,
        [hashtable]$Body
    )
    Invoke-RestMethod `
        -Uri $Uri `
        -Method Post `
        -ContentType "application/json" `
        -Body ($Body | ConvertTo-Json -Depth 8)
}

function Wait-Health {
    param([string]$BaseUrl)
    for ($i = 0; $i -lt 30; $i++) {
        try {
            $health = Invoke-RestMethod -Uri "$BaseUrl/health" -Method Get
            if ($health.status -eq "ok") {
                return
            }
        } catch {
            Start-Sleep -Seconds 1
        }
    }
    throw "Backend did not become healthy: $BaseUrl"
}

if (-not (Test-Path -LiteralPath $PdfPath)) {
    throw "PDF does not exist: $PdfPath"
}

Require-Env "MODEL_PROVIDER"
Require-Env "MODEL_BASE_URL"
Require-Env "MODEL_API_KEY"
Require-Env "EMBEDDING_MODEL"
Require-Env "EMBEDDING_DIMENSION"
Require-Env "MINERU_API_TOKEN"

$backendDir = Split-Path -Parent $PSScriptRoot
$serverProcess = $null

try {
    if ($StartServer) {
        $env:MODEL_PROVIDER = [Environment]::GetEnvironmentVariable("MODEL_PROVIDER", "Process")
        $env:MODEL_BASE_URL = [Environment]::GetEnvironmentVariable("MODEL_BASE_URL", "Process")
        $env:MODEL_API_KEY = [Environment]::GetEnvironmentVariable("MODEL_API_KEY", "Process")
        $env:EMBEDDING_MODEL = [Environment]::GetEnvironmentVariable("EMBEDDING_MODEL", "Process")
        $env:EMBEDDING_DIMENSION = [Environment]::GetEnvironmentVariable("EMBEDDING_DIMENSION", "Process")
        $env:MINERU_API_TOKEN = [Environment]::GetEnvironmentVariable("MINERU_API_TOKEN", "Process")

        $serverProcess = Start-Process `
            -FilePath "python" `
            -ArgumentList @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "$Port") `
            -WorkingDirectory $backendDir `
            -WindowStyle Hidden `
            -PassThru
        $ApiBaseUrl = "http://127.0.0.1:$Port"
    }

    Wait-Health $ApiBaseUrl

    Write-Host "Uploading PDF..."
    $ingest = Invoke-RestMethod `
        -Uri "$ApiBaseUrl/papers/ingest" `
        -Method Post `
        -Form @{ title = [IO.Path]::GetFileNameWithoutExtension($PdfPath); file = Get-Item $PdfPath }
    $paperId = $ingest.paper_id
    Write-Host "paper_id=$paperId"

    Write-Host "Submitting MinerU parse..."
    $parse = Invoke-RestMethod -Uri "$ApiBaseUrl/papers/$paperId/parse" -Method Post
    Write-Host "task_id=$($parse.task_id) mineru_state=$($parse.mineru_state)"

    for ($i = 0; $i -lt $ParseMaxPolls; $i++) {
        Start-Sleep -Seconds $ParsePollSeconds
        $poll = Invoke-RestMethod -Uri "$ApiBaseUrl/papers/$paperId/parse/poll" -Method Post
        Write-Host "poll=$($i + 1) status=$($poll.status) stage=$($poll.stage) mineru_state=$($poll.mineru_state)"

        if ($poll.status -eq "failed" -or $poll.mineru_state -eq "failed") {
            throw "MinerU parse failed: $($poll.error_message)"
        }
        if ($poll.mineru_state -eq "done") {
            break
        }
        if ($i -eq ($ParseMaxPolls - 1)) {
            throw "MinerU parse did not finish within poll limit."
        }
    }

    Write-Host "Building evidence..."
    $evidence = Invoke-RestMethod -Uri "$ApiBaseUrl/papers/$paperId/evidence/build" -Method Post
    Write-Host "evidence_count=$($evidence.evidence_count)"
    if ($evidence.evidence_count -lt 1) {
        throw "Evidence build returned no evidence units."
    }

    Write-Host "Building embeddings..."
    $embeddings = Invoke-RestMethod -Uri "$ApiBaseUrl/papers/$paperId/embeddings/build" -Method Post
    Write-Host "embedded_count=$($embeddings.embedded_count) skipped_count=$($embeddings.skipped_count)"
    if ($embeddings.embedded_count -lt 1) {
        throw "Embedding build returned no vectors."
    }

    foreach ($query in $Queries) {
        Write-Host "Searching: $query"
        $search = Invoke-JsonPost -Uri "$ApiBaseUrl/evidence/search" -Body @{
            query = $query
            top_k = 5
        }
        if ($search.evidence.Count -lt 1) {
            throw "Search returned no evidence for query: $query"
        }
        $top = $search.evidence[0]
        Write-Host "top evidence_id=$($top.evidence_id) page=$($top.page) score=$($top.score)"
        Write-Host ($top.content.Substring(0, [Math]::Min(240, $top.content.Length)))
    }

    Write-Host "Smoke test passed for paper_id=$paperId"
} finally {
    if ($serverProcess -and -not $serverProcess.HasExited) {
        Stop-Process -Id $serverProcess.Id -Force
    }
}
