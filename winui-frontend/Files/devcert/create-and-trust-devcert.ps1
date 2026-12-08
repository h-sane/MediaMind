# Run this in an ELEVATED PowerShell window.
# Creates a self-signed code-signing cert matching Files' package Publisher (CN=Files) and trusts
# it for sideloading only (TrustedPeople, never the root store), so Add-AppxPackage accepts MSIX
# packages signed with it. The private key stays in your user store and cannot be exported:
# sign with  -p:PackageCertificateThumbprint=<thumbprint>.

$ErrorActionPreference = "Stop"
$cerPath = Join-Path $PSScriptRoot "mediamind-dev.cer"

$cert = New-SelfSignedCertificate `
    -Type Custom `
    -Subject "CN=Files" `
    -KeyUsage DigitalSignature `
    -KeyExportPolicy NonExportable `
    -FriendlyName "MediaMind Files Dev Cert" `
    -CertStoreLocation "Cert:\CurrentUser\My" `
    -TextExtension @("2.5.29.37={text}1.3.6.1.5.5.7.3.3", "2.5.29.19={text}")

Export-Certificate -Cert $cert -FilePath $cerPath | Out-Null
Import-Certificate -FilePath $cerPath -CertStoreLocation "Cert:\LocalMachine\TrustedPeople" | Out-Null

Write-Host "Done. Cert thumbprint: $($cert.Thumbprint)"
Write-Host "CER: $cerPath"
