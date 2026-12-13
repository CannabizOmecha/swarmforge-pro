#Requires -Version 5.1
<#
.SYNOPSIS
  Creates or updates the AEGIS-MoE-Safety-Governance repository ruleset.

.DESCRIPTION
  Verifies GitHub CLI authentication, verifies that the required CI check exists on
  both target branches, creates or updates the ruleset, and reads the effective
  branch rules back from GitHub. No destructive push or branch-deletion test is run.
#>

[CmdletBinding()]
param(
    [string]$Owner = "CannabizOmecha",
    [string]$Repo = "swarmforge-pro",
    [string]$RulesetName = "AEGIS-MoE-Safety-Governance",
    [string]$RequiredCheckContext = "test",
    [string[]]$Branches = @("main", "aegis-moe-foundation")
)

$ErrorActionPreference = "Stop"

function Invoke-Gh {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)
    & gh @Arguments | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "GitHub CLI command failed with exit code $LASTEXITCODE: gh $($Arguments -join ' ')"
    }
}

function Invoke-GhOutput {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)
    $output = & gh @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "GitHub CLI command failed with exit code $LASTEXITCODE: gh $($Arguments -join ' ')"
    }
    return $output
}

function Invoke-GhJson {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)
    $output = Invoke-GhOutput -Arguments $Arguments
    return ($output | ConvertFrom-Json)
}

function Test-CommandExists {
    param([Parameter(Mandatory = $true)][string]$Name)
    return [bool](Get-Command $Name -ErrorAction SilentlyContinue)
}

function Get-BranchCheckNames {
    param([Parameter(Mandatory = $true)][string]$Branch)

    $runs = Invoke-GhJson -Arguments @(
        "run", "list",
        "--repo", "$Owner/$Repo",
        "--branch", $Branch,
        "--limit", "20",
        "--json", "databaseId,workflowName,headBranch,status,conclusion,createdAt"
    )

    $successfulRuns = @($runs | Where-Object { $_.conclusion -eq "success" } | Sort-Object createdAt -Descending)
    if ($successfulRuns.Count -eq 0) {
        throw "No successful GitHub Actions run was found for branch '$Branch'. Add or fix CI before enforcing the '$RequiredCheckContext' required check."
    }

    $checkNames = New-Object System.Collections.Generic.HashSet[string]
    foreach ($run in $successfulRuns) {
        $jobs = Invoke-GhJson -Arguments @(
            "run", "view", [string]$run.databaseId,
            "--repo", "$Owner/$Repo",
            "--json", "jobs"
        )
        foreach ($job in $jobs.jobs) {
            [void]$checkNames.Add([string]$job.name)
        }
    }

    return @($checkNames)
}

function New-RulesetPayload {
    $statusCheck = @{ context = $RequiredCheckContext }
    $statusChecks = @($statusCheck)

    $rules = @(
        @{ type = "deletion" },
        @{ type = "non_fast_forward" },
        @{
            type = "pull_request"
            parameters = @{
                allowed_merge_methods = @("merge", "squash", "rebase")
                dismiss_stale_reviews_on_push = $true
                require_code_owner_review = $false
                require_last_push_approval = $true
                required_approving_review_count = 1
                required_review_thread_resolution = $true
                required_reviewers = @()
            }
        },
        @{
            type = "required_status_checks"
            parameters = @{
                do_not_enforce_on_create = $false
                required_status_checks = $statusChecks
                strict_required_status_checks_policy = $true
            }
        }
    )

    $refIncludes = @($Branches | ForEach-Object { "refs/heads/$_" })
    $payload = [ordered]@{
        name = $RulesetName
        target = "branch"
        enforcement = "active"
        bypass_actors = @()
        conditions = [ordered]@{
            ref_name = [ordered]@{
                include = $refIncludes
                exclude = @()
            }
        }
        rules = $rules
    }

    return ($payload | ConvertTo-Json -Depth 32)
}

try {
    Write-Host "AEGIS-MoE governance installer"
    Write-Host "Repository: $Owner/$Repo"

    if (-not (Test-CommandExists -Name "gh")) {
        throw "GitHub CLI was not found. Install it with: winget install --id GitHub.cli --exact"
    }

    Invoke-Gh -Arguments @("auth", "status")
    $login = Invoke-GhOutput -Arguments @("api", "user", "--jq", ".login")
    Write-Host "Authenticated GitHub account: $login"

    $repoInfo = Invoke-GhJson -Arguments @("repo", "view", "$Owner/$Repo", "--json", "viewerPermission,nameWithOwner")
    if ([string]$repoInfo.viewerPermission -ne "ADMIN") {
        throw "Account '$login' does not have ADMIN permission on $($repoInfo.nameWithOwner). Sign in with an account that has repository administrator rights."
    }

    foreach ($branch in $Branches) {
        Write-Host "Checking CI context on branch '$branch'..."
        $checks = Get-BranchCheckNames -Branch $branch
        Write-Host ("Detected check contexts on '{0}': {1}" -f $branch, ($checks -join ", "))
        if ($checks -notcontains $RequiredCheckContext) {
            throw "Branch '$branch' does not have a successful check context named '$RequiredCheckContext'. Expected contexts: $($checks -join ', ')"
        }
    }

    $payloadJson = New-RulesetPayload
    $payloadPath = Join-Path ([System.IO.Path]::GetTempPath()) ("aegis-ruleset-{0}.json" -f [Guid]::NewGuid().ToString("N"))
    [System.IO.File]::WriteAllText($payloadPath, $payloadJson, [System.Text.UTF8Encoding]::new($false))

    try {
        $rulesets = @(Invoke-GhJson -Arguments @("api", "repos/$Owner/$Repo/rulesets", "--paginate"))
        $existing = $rulesets | Where-Object { $_.name -eq $RulesetName } | Select-Object -First 1

        if ($null -ne $existing) {
            Write-Host "Updating existing ruleset '$RulesetName' (ID $($existing.id))..."
            Invoke-Gh -Arguments @(
                "api", "--method", "PUT",
                "repos/$Owner/$Repo/rulesets/$($existing.id)",
                "-H", "Accept: application/vnd.github+json",
                "-H", "X-GitHub-Api-Version: 2026-03-10",
                "--input", $payloadPath
            )
            $rulesetId = [string]$existing.id
        } else {
            Write-Host "Creating ruleset '$RulesetName'..."
            $created = Invoke-GhJson -Arguments @(
                "api", "--method", "POST",
                "repos/$Owner/$Repo/rulesets",
                "-H", "Accept: application/vnd.github+json",
                "-H", "X-GitHub-Api-Version: 2026-03-10",
                "--input", $payloadPath
            )
            $rulesetId = [string]$created.id
        }
    } finally {
        Remove-Item -LiteralPath $payloadPath -Force -ErrorAction SilentlyContinue
    }

    Write-Host "Saved ruleset ID: $rulesetId"
    Write-Host "Checking effective rules on both protected branches..."

    $savedRuleset = Invoke-GhJson -Arguments @("api", "repos/$Owner/$Repo/rulesets/$rulesetId")
    $failures = New-Object System.Collections.Generic.List[string]

    if ([string]$savedRuleset.enforcement -ne "active") {
        $failures.Add("Ruleset enforcement is '$($savedRuleset.enforcement)', expected 'active'.")
    }
    if ($null -ne $savedRuleset.bypass_actors -and @($savedRuleset.bypass_actors).Count -ne 0) {
        $failures.Add("Ruleset has non-empty bypass actors.")
    }

    foreach ($branch in $Branches) {
        $effectiveRules = @(Invoke-GhJson -Arguments @("api", "repos/$Owner/$Repo/rules/branches/$branch", "--paginate"))
        $types = @($effectiveRules | ForEach-Object { [string]$_.type })

        $requiredTypes = @("deletion", "non_fast_forward", "pull_request", "required_status_checks")
        foreach ($requiredType in $requiredTypes) {
            if ($types -notcontains $requiredType) {
                $failures.Add("Branch '$branch' is missing effective rule type '$requiredType'.")
            }
        }

        if ($failures.Count -eq 0) {
            Write-Host "PASS: $branch"
        } else {
            Write-Host "FAIL: $branch"
        }
    }

    if ($failures.Count -gt 0) {
        foreach ($failure in $failures) {
            Write-Host "FAILURE DETAIL: $failure"
        }
        throw "Ruleset readback verification failed."
    }

    Write-Host "SUCCESS: ruleset is active, has no bypass actors, and effective protections were read back for both branches."
    exit 0
} catch {
    Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host "No destructive push or deletion test was attempted." -ForegroundColor Yellow
    exit 1
}
