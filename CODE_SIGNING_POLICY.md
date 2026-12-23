# Code Signing Policy

This document describes the code signing status and policy for **Moltskin Browser** (`https://github.com/yushui2022/Moltskin-Browser`).

## macOS Code Signing (Active)
- macOS Apple Silicon `.dmg` releases are signed with an **Apple Developer ID Application** certificate (`Shanghai Wenma Artificial Intelligence Technology Co., Ltd`) and notarized via Apple's Notary Service (`spctl --assess` verified, stapled ticket, and `.sha256` checksum published with every release).

## Windows Code Signing (Azure Trusted Signing Rollout)
- Windows `x64` releases (`Setup-x64.exe` and portable `.zip`) ship with full `SHA256SUMS.txt` digests verified fail-closed by the built-in updater.
- `release/windows/build_release.ps1` includes fail-closed Authenticode signing and `Get-AuthenticodeSignature` verification via **Azure Trusted Signing** (`-SigningMode azure`) or local PFX/EV certificates (`-SigningMode pfx` / `thumbprint`); see [`docs/windows-code-signing.md`](docs/windows-code-signing.md).

## Access Controls & Integrity
- Release maintainers enforce Multi-Factor Authentication (MFA) on GitHub and signing accounts.
- Every release artifact is published with SHA-256 digests and can be independently verified locally via `scripts/verify_moltskin.py`.
