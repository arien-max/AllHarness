# Code signing policy

> **Status:** ready for the SignPath Foundation open-source application. Until the application is approved, Windows packages published in `unsigned` mode are explicit **pre-releases** and must not be described as signed.

Free code signing provided by [SignPath.io](https://about.signpath.io/), certificate by [SignPath Foundation](https://signpath.org/).

Signed Windows files show **SignPath Foundation** as publisher because the certificate belongs to the foundation, not to the AllHarness project. A valid signature means the artifact was produced by the repository's automated GitHub Actions release workflow from the audited source tree; it does not mean SignPath Foundation developed or operates AllHarness.

## What gets signed

Only release artifacts built by the automated `release-windows.yml` workflow are eligible for signing:

1. inner native launchers `allharness.exe` and `allharnessw.exe`;
2. the outer Inno Setup installer `AllHarness-Setup-<version>-x64.exe`.

Nothing built on a maintainer's workstation is signed through the project workflow. AllHarness signs only binaries built from its own source code. Upstream components, including the pinned Python embeddable runtime and Inno Setup compiler/runtime pieces, are distributed as supplied by their upstream projects and are not re-signed as AllHarness-owned code. The release verifier inventories their Authenticode status and signer subjects instead of hiding them.

## Trusted build and release boundary

The release workflow is triggered only by a semantic version tag matching `v*.*.*` or by an explicit manual dispatch. It must:

- run on GitHub-hosted `windows-latest` runners;
- run the `test_agent_board*.py` standard-library test suite before packaging;
- compile the unsigned bundle from the checked-out source;
- submit the unsigned artifact that was uploaded as a GitHub Actions artifact to SignPath;
- repackage the portable ZIP only after the inner executables have been signed or deliberately left unsigned;
- verify Authenticode status, SHA-256 digest use, timestamp presence, and signer subjects before release;
- generate `SHA256SUMS.txt` and GitHub SLSA build-provenance attestations;
- mark every `unsigned` mode release as a GitHub pre-release.

Manual approval in SignPath is required for every signing request. The workflow must not work around SignPath trusted-build restrictions, self-hosted-runner restrictions, artifact provenance checks, or approval requirements.

## Team roles

The project keeps the following roles explicit in the canonical repository. Team and owner links reference the canonical `allharness` GitHub organization; individual names are managed via GitHub team membership rather than hardcoded in this document.

| Role | Responsibility | Membership reference |
|---|---|---|
| Committers / authors | May merge trusted source changes without a second committer only when repository rules allow it; must still review all external and automated-agent contributions. | Maintainers team with write access: `https://github.com/arien-max/teams/maintainers` |
| Reviewers | Review every pull request from non-committers, with special attention to build scripts, packaging, CI, signing configuration, dependencies, and release documentation. | Maintainers team with write access: `https://github.com/arien-max/teams/maintainers` |
| Approvers | Decide whether a specific release may be signed and approve each SignPath signing request. Approvers must not treat CI success alone as approval evidence. | Repository owners: `https://github.com/arien-max/people?query=role%3Aowner` |

Role separation rule: a committer may also be a reviewer in a small project, but external pull requests require review by a committer other than the author when staffing permits, and every signing request requires an approver's separate manual decision. All committers, reviewers, and approvers must use multi-factor authentication for both GitHub and SignPath.

## Open-source and licensing commitments

AllHarness is distributed under the MIT License without commercial dual-licensing. The signed package must not add proprietary, non-open-source components. System libraries and upstream open-source runtime components may be included as permitted by their licenses and the SignPath Foundation terms. The project must remain actively maintained, publicly documented, and released in the same form that is submitted for signing.

AllHarness is a local multi-agent coordination tool. It is not malware, not a potentially unwanted program, and not a hacking tool designed to identify or exploit vulnerabilities or circumvent execution-environment security.

## Privacy and user interaction

AllHarness has **zero telemetry**.

This program will not transfer any information to other networked systems unless specifically requested by the user or the person installing or operating it.

Local state, tokens, task records, logs, and configuration remain on the user's machine in the user-selected workspace or private state directory. Network access occurs only when the user explicitly configures or invokes a networked integration, such as a model-provider API, a local MCP/client connection, or a browser page the user asked to open. Third-party services configured by the user are governed by those services' own privacy policies.

The installer announces system integration choices before applying them: adding the install directory to the current user's PATH, creating shortcuts, and optional sign-in startup are installer tasks. Administrative or per-machine installation requires an explicit scope choice/elevated install. AllHarness can be removed through Windows Settings → Apps; uninstalling removes installed files and installer-created integration while leaving user-created workspace data alone.

## Security reports

Security issues must be reported privately through the channel documented in [`SECURITY.md`](../../SECURITY.md) or the canonical repository's private vulnerability-reporting mechanism. Do not open a public issue containing exploit details, credentials, real board records, or production data. Include the release version, operating system, expected/observed behavior, and a minimal safe reproduction with secrets and user paths redacted.

Suspected abuse of a SignPath Foundation signature can also be reported to SignPath Foundation support with concise evidence, as described in the foundation's terms.

## User verification

After installation, strict verification of an installed tree and the installer can be run on Windows 10/11 with:

```powershell
pwsh -NoProfile -File packaging/release/verify_signatures.ps1 `
  -InstallDir "$env:LOCALAPPDATA\Programs\AllHarness" `
  -InstallerPath ".\AllHarness-Setup-<version>-x64.exe"
```

For an intentionally unsigned local prototype, add `-AllowUnsignedLauncher`. That mode accepts only files whose status is exactly `NotSigned`; invalid, corrupt, untrusted, hash-mismatched, malformed, non-SHA-256, or untimestamped signed files still fail.

`certum` mode, when configured, is an operational fallback outside the SignPath Foundation program. Releases signed that way must not be represented as SignPath Foundation signed releases.
