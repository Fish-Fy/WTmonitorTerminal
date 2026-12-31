# 在当前用户下为 WTMonitorTerminal.exe 写入可选的本机 Authenticode 自签名。
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [Parameter(Position = 0)]
    [string]$Exe = (Join-Path $PSScriptRoot 'WTMonitorTerminal.exe')
)

$ErrorActionPreference = 'Stop'
$target = Get-Item -LiteralPath $Exe -Force
if ($target -isnot [IO.FileInfo] -or $target.Name -ine 'WTMonitorTerminal.exe' -or
    ($target.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
    $target.VersionInfo.ProductName -cne 'WTMonitorTerminal') {
    throw '签名目标必须是 WTMonitorTerminal.exe 普通程序文件。'
}

$subject = 'CN=WTMonitorTerminal Local Code Signing'
$friendly = 'WTMonitorTerminal local code signing'
$now = Get-Date
$certificates = @(Get-ChildItem -Path 'Cert:\CurrentUser\My' -CodeSigningCert |
    Where-Object { $_.Subject -ceq $subject -and $_.FriendlyName -ceq $friendly -and
        $_.HasPrivateKey -and $_.NotBefore -le $now -and $_.NotAfter -gt $now } |
    Sort-Object NotAfter -Descending)
$embeddedStates = @('Valid', 'NotTrusted', 'UnknownError')
$existing = Get-AuthenticodeSignature -LiteralPath $target.FullName
if ($existing.Status -ne 'NotSigned' -or $existing.SignatureType -ne 'None') {
    if ($existing.SignatureType -eq 'Authenticode' -and $existing.Status -in $embeddedStates -and
        $certificates.Thumbprint -contains $existing.SignerCertificate.Thumbprint) {
        Write-Host "本机签名已存在。Windows 校验状态为 $($existing.Status)。"
        return
    }
    throw "已有签名或签名状态异常（$($existing.Status)），请使用该版本的原始 EXE。"
}

if (-not $PSCmdlet.ShouldProcess($target.FullName, '写入本机 Authenticode 自签名')) {
    return
}

$certificate = $certificates | Select-Object -First 1
if (-not $certificate) {
    $certificate = New-SelfSignedCertificate -Type CodeSigningCert -Subject $subject -FriendlyName $friendly `
        -CertStoreLocation 'Cert:\CurrentUser\My' -KeyAlgorithm RSA -KeyLength 3072 `
        -HashAlgorithm SHA256 -KeyExportPolicy NonExportable -NotAfter $now.AddYears(3)
}

$originalHash = (Get-FileHash -LiteralPath $target.FullName -Algorithm SHA256).Hash
$candidate = Join-Path $target.DirectoryName ('.wt-sign-' + [Guid]::NewGuid().ToString('N') + '.exe')
try {
    Copy-Item -LiteralPath $target.FullName -Destination $candidate
    $null = Set-AuthenticodeSignature -LiteralPath $candidate -Certificate $certificate `
        -HashAlgorithm SHA256 -IncludeChain Signer -Confirm:$false
    $verified = Get-AuthenticodeSignature -LiteralPath $candidate
    if ($verified.SignatureType -ne 'Authenticode' -or $verified.Status -notin $embeddedStates -or
        $verified.SignerCertificate.Thumbprint -ne $certificate.Thumbprint) {
        throw "未通过签名验证（$($verified.Status)）。"
    }
    if ((Get-FileHash -LiteralPath $target.FullName -Algorithm SHA256).Hash -ne $originalHash) {
        throw '签名期间目标程序已更换，请重新执行。'
    }
    [IO.File]::Replace($candidate, $target.FullName, [NullString]::Value)
} finally {
    if (Test-Path -LiteralPath $candidate) {
        Remove-Item -LiteralPath $candidate
    }
}

Write-Host "已写入 Authenticode 自签名。Windows 校验状态为 $($verified.Status)。"
if ($verified.Status -ne 'Valid') {
    Write-Host $verified.StatusMessage
}
Write-Host 'Windows 仍会单独检查 SmartScreen 信誉。'
