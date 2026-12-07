#requires -Version 5.1
<#
.SYNOPSIS
  Verify Authenticode coverage for AllHarness Windows install trees and installers.

.DESCRIPTION
  Recursively checks .exe, .dll, and .pyd files. A strict run requires every file
  to have Status=Valid, an embedded SHA-256 Authenticode digest, a timestamp
  countersignature, and a signer certificate subject. File SHA-256 hashes are
  inventoried for audit evidence and optional JSON output.

  -AllowUnsignedLauncher is only for local unsigned prototype testing. It relaxes
  files whose status is exactly NotSigned (including unsigned prototype launchers
  and their unsigned local dependencies), but it never relaxes invalid, corrupt,
  hash-mismatched, untrusted, or otherwise bad signatures.
#>
[CmdletBinding()]
param(
    [string]$InstallDir,
    [string]$InstallerPath,
    [switch]$AllowUnsignedLauncher,
    [string]$ReportPath,
    [ValidateRange(1, 16)]
    [int]$ThrottleLimit = 4
)

$ErrorActionPreference = 'Stop'

function Invoke-VerifyOneFile {
    param(
        [string]$Path,
        [bool]$AllowUnsigned
    )

    function Get-PeAuthenticodeDigestAlgorithms {
        param([string]$FilePath)

        $bytes = [System.IO.File]::ReadAllBytes($FilePath)
        if ($bytes.Length -lt 0x40) { return @() }
        $peOffset = [System.BitConverter]::ToUInt32($bytes, 0x3c)
        if ([int64]$peOffset + 24 -ge $bytes.Length) { return @() }
        $optOffset = [int64]$peOffset + 24
        $magic = [System.BitConverter]::ToUInt16($bytes, [int]$optOffset)
        if ($magic -eq 0x10b) {
            $ddOffset = $optOffset + 96
        } elseif ($magic -eq 0x20b) {
            $ddOffset = $optOffset + 112
        } else {
            return @()
        }
        $certDirOffset = [int64]$ddOffset + (8 * 4)
        if ($certDirOffset + 8 -gt $bytes.Length) { return @() }
        $certOffset = [System.BitConverter]::ToUInt32($bytes, [int]$certDirOffset)
        $certSize = [System.BitConverter]::ToUInt32($bytes, [int]($certDirOffset + 4))
        if ($certOffset -eq 0 -or $certSize -lt 8 -or ([int64]$certOffset + [int64]$certSize) -gt $bytes.Length) { return @() }

        $results = New-Object System.Collections.Generic.List[string]
        $cursor = [int64]$certOffset
        $end = [int64]$certOffset + [int64]$certSize
        while ($cursor + 8 -le $end) {
            $entryLength = [System.BitConverter]::ToUInt32($bytes, [int]$cursor)
            $certType = [System.BitConverter]::ToUInt16($bytes, [int]($cursor + 6))
            if ($entryLength -lt 8 -or ($cursor + [int64]$entryLength) -gt $bytes.Length) { break }
            if ($certType -eq 2) {
                $blobLength = [int]$entryLength - 8
                $blob = New-Object byte[] $blobLength
                [Array]::Copy($bytes, [int]($cursor + 8), $blob, 0, $blobLength)
                try {
                    Add-Type -AssemblyName System.Security -ErrorAction SilentlyContinue
                    $cms = [System.Security.Cryptography.Pkcs.SignedCms]::new()
                    $cms.Decode($blob)
                    foreach ($signer in $cms.SignerInfos) {
                        $label = $signer.DigestAlgorithm.FriendlyName
                        if ([string]::IsNullOrWhiteSpace($label)) { $label = $signer.DigestAlgorithm.Value }
                        $results.Add($label)
                    }
                } catch {
                    $results.Add('decode-error: ' + $_.Exception.Message)
                }
            }
            $aligned = [int64]$entryLength
            $remainder = $aligned % 8
            if ($remainder -ne 0) { $aligned += (8 - $remainder) }
            $cursor += $aligned
        }
        return $results.ToArray()
    }

    $problems = New-Object System.Collections.Generic.List[string]
    $warnings = New-Object System.Collections.Generic.List[string]
    $sha256 = ''
    $status = 'Error'
    $statusMessage = ''
    $subject = ''
    $issuer = ''
    $thumbprint = ''
    $timestamped = $false
    $digestAlgorithms = @()
    $hasSha256Digest = $false
    $allowedUnsigned = $false

    try {
        $sha256 = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
    } catch {
        $problems.Add('unable to compute file SHA-256: ' + $_.Exception.Message)
    }

    try {
        $signature = Get-AuthenticodeSignature -LiteralPath $Path
        $status = [string]$signature.Status
        $statusMessage = [string]$signature.StatusMessage
        $timestamped = ($null -ne $signature.TimeStamperCertificate)
        if ($null -ne $signature.SignerCertificate) {
            $subject = [string]$signature.SignerCertificate.Subject
            $issuer = [string]$signature.SignerCertificate.Issuer
            $thumbprint = [string]$signature.SignerCertificate.Thumbprint
        }
    } catch {
        $status = 'Error'
        $statusMessage = $_.Exception.Message
        $problems.Add('Get-AuthenticodeSignature failed: ' + $_.Exception.Message)
    }

    try {
        $digestAlgorithms = @(Get-PeAuthenticodeDigestAlgorithms -FilePath $Path)
        foreach ($algorithm in $digestAlgorithms) {
            if ($algorithm -match 'sha256' -or $algorithm -eq '2.16.840.1.101.3.4.2.1') {
                $hasSha256Digest = $true
            }
        }
    } catch {
        $problems.Add('unable to inspect Authenticode digest algorithm: ' + $_.Exception.Message)
    }

    if ($status -eq 'Valid') {
        if (-not $subject) { $problems.Add('valid signature has no signer certificate subject') }
        if (-not $timestamped) { $problems.Add('timestamp countersignature is missing') }
        if (-not $hasSha256Digest) {
            $seen = if ($digestAlgorithms.Count) { $digestAlgorithms -join ', ' } else { 'none detected' }
            $problems.Add("embedded SHA-256 Authenticode digest not detected (seen: $seen)")
        }
    } elseif ($status -eq 'NotSigned') {
        if ($AllowUnsigned) {
            $allowedUnsigned = $true
            $warnings.Add('unsigned file allowed by -AllowUnsignedLauncher prototype mode')
        } else {
            $problems.Add('file is not signed')
        }
    } elseif ($status -ne 'Error') {
        $problems.Add("Authenticode status is $status instead of Valid")
    }

    [pscustomobject]@{
        Path = $Path
        FileName = [System.IO.Path]::GetFileName($Path)
        Extension = [System.IO.Path]::GetExtension($Path).ToLowerInvariant()
        Sha256 = $sha256
        Status = $status
        StatusMessage = $statusMessage
        DigestAlgorithms = @($digestAlgorithms)
        HasSha256Digest = $hasSha256Digest
        Timestamped = $timestamped
        SignerSubject = $subject
        SignerIssuer = $issuer
        SignerThumbprint = $thumbprint
        AllowedUnsigned = $allowedUnsigned
        Problems = @($problems.ToArray())
        Warnings = @($warnings.ToArray())
        Failed = ($problems.Count -gt 0)
    }
}

if ([string]::IsNullOrWhiteSpace($InstallDir) -and [string]::IsNullOrWhiteSpace($InstallerPath)) {
    Write-Host '[verify] ERROR: pass -InstallDir <dir>, -InstallerPath <exe>, or both'
    exit 2
}

$extensions = @('.exe', '.dll', '.pyd')
$files = New-Object System.Collections.Generic.List[string]
$seenPaths = @{}

if (-not [string]::IsNullOrWhiteSpace($InstallDir)) {
    if (-not (Test-Path -LiteralPath $InstallDir -PathType Container)) {
        Write-Host "[verify] ERROR: install directory does not exist: $InstallDir"
        exit 2
    }
    $root = (Resolve-Path -LiteralPath $InstallDir).Path
    Get-ChildItem -LiteralPath $root -Recurse -File | ForEach-Object {
        $ext = $_.Extension.ToLowerInvariant()
        if ($extensions -contains $ext) {
            $key = $_.FullName.ToLowerInvariant()
            if (-not $seenPaths.ContainsKey($key)) {
                $seenPaths[$key] = $true
                $files.Add($_.FullName)
            }
        }
    }
}

if (-not [string]::IsNullOrWhiteSpace($InstallerPath)) {
    if (-not (Test-Path -LiteralPath $InstallerPath -PathType Leaf)) {
        Write-Host "[verify] ERROR: installer does not exist: $InstallerPath"
        exit 2
    }
    $installerFull = (Resolve-Path -LiteralPath $InstallerPath).Path
    $installerExt = [System.IO.Path]::GetExtension($installerFull).ToLowerInvariant()
    if ($extensions -notcontains $installerExt) {
        Write-Host "[verify] ERROR: installer extension must be one of $($extensions -join ', '): $installerFull"
        exit 2
    }
    $key = $installerFull.ToLowerInvariant()
    if (-not $seenPaths.ContainsKey($key)) {
        $seenPaths[$key] = $true
        $files.Add($installerFull)
    }
}

if ($files.Count -eq 0) {
    Write-Host '[verify] ERROR: no .exe, .dll, or .pyd files found in the requested scope'
    exit 2
}

$orderedFiles = @($files.ToArray() | Sort-Object)
$scanFunction = ${function:Invoke-VerifyOneFile}.ToString()
$allowUnsigned = [bool]$AllowUnsignedLauncher
$useParallel = ($PSVersionTable.PSVersion.Major -ge 7) -and ($ThrottleLimit -gt 1) -and ($orderedFiles.Count -gt 8)

Write-Host "[verify] scanning $($orderedFiles.Count) PE files (parallel=$useParallel, allowUnsignedLauncher=$allowUnsigned)"
if ($useParallel) {
    $records = @($orderedFiles | ForEach-Object -Parallel {
        $fn = [scriptblock]::Create($using:scanFunction)
        $allow = [bool]$using:allowUnsigned
        & $fn $_ $allow
    } -ThrottleLimit $ThrottleLimit)
} else {
    $records = @(foreach ($file in $orderedFiles) {
        Invoke-VerifyOneFile -Path $file -AllowUnsigned $allowUnsigned
    })
}
$records = @($records | Sort-Object Path)

$failed = @($records | Where-Object { $_.Failed })
$valid = @($records | Where-Object { $_.Status -eq 'Valid' })
$unsignedAllowed = @($records | Where-Object { $_.AllowedUnsigned })
$notSigned = @($records | Where-Object { $_.Status -eq 'NotSigned' })

Write-Host "[verify] status counts: valid=$($valid.Count) unsigned=$($notSigned.Count) failed=$($failed.Count) total=$($records.Count)"
Write-Host '[verify] signer certificate subject statistics:'
$subjectGroups = @($valid | Group-Object SignerSubject | Sort-Object Count -Descending)
if ($subjectGroups.Count) {
    foreach ($group in $subjectGroups) {
        $subject = if ([string]::IsNullOrWhiteSpace($group.Name)) { '(empty subject)' } else { $group.Name }
        Write-Host "  $($group.Count)x  $subject"
    }
} else {
    Write-Host '  (no valid signed files)'
}
if ($notSigned.Count) {
    Write-Host "  $($notSigned.Count)x  (unsigned)"
}

if ($unsignedAllowed.Count) {
    Write-Host "[verify] WARNING: $($unsignedAllowed.Count) unsigned files were accepted only because -AllowUnsignedLauncher is present"
    foreach ($record in @($unsignedAllowed | Select-Object -First 10)) {
        Write-Host "  unsigned-allowed: $($record.Path)"
    }
    if ($unsignedAllowed.Count -gt 10) { Write-Host "  ... $($unsignedAllowed.Count - 10) more" }
}

if ($failed.Count) {
    Write-Host '[verify] FAIL details:'
    foreach ($record in @($failed | Select-Object -First 40)) {
        Write-Host "  FAIL $($record.Path)"
        Write-Host "       status=$($record.Status) sha256=$($record.Sha256) timestamped=$($record.Timestamped) subject=$($record.SignerSubject)"
        Write-Host "       problems=$(($record.Problems) -join '; ')"
    }
    if ($failed.Count -gt 40) { Write-Host "  ... $($failed.Count - 40) more failures" }
}

if (-not [string]::IsNullOrWhiteSpace($ReportPath)) {
    $report = [ordered]@{
        generatedAt = (Get-Date).ToUniversalTime().ToString('o')
        installDir = $InstallDir
        installerPath = $InstallerPath
        allowUnsignedLauncher = $allowUnsigned
        summary = [ordered]@{
            total = $records.Count
            valid = $valid.Count
            unsigned = $notSigned.Count
            unsignedAllowed = $unsignedAllowed.Count
            failed = $failed.Count
        }
        signerSubjects = @($subjectGroups | ForEach-Object {
            [ordered]@{ subject = $_.Name; count = $_.Count }
        })
        files = $records
    }
    $parent = Split-Path -Parent $ReportPath
    if ($parent) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
    ($report | ConvertTo-Json -Depth 8) | Set-Content -LiteralPath $ReportPath -Encoding utf8
    Write-Host "[verify] wrote JSON report: $ReportPath"
}

if ($failed.Count) {
    Write-Host "[verify] FAIL: $($failed.Count) of $($records.Count) files did not meet the signature policy"
    exit 1
}

Write-Host "[verify] PASS: all $($records.Count) files meet the requested signature policy"
exit 0
