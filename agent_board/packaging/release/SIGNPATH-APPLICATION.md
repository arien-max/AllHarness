# SignPath Foundation application runbook

This runbook is the operator checklist for applying to the SignPath Foundation open-source program and enabling the `signpath` mode of `workflows/release-windows.yml`. It is intentionally explicit: incomplete identity, review, privacy, or artifact metadata setup is the usual reason an application or signing request is rejected.

## 1. Application checklist

Before submitting the application, verify every item with evidence rather than memory:

- [ ] The canonical repository is public, actively maintained, and owned by the team applying for signing.
- [ ] The project has already published the Windows artifact shape that will be signed (an unsigned pre-release is acceptable before approval).
- [ ] The download/release page describes AllHarness functionality and links to the **Code signing policy**.
- [ ] `LICENSE` is MIT or another OSI-approved license, with no commercial dual-licensing for signed components.
- [ ] No proprietary/non-open-source component is added to the signed package. Upstream open-source runtime components are only bundled, not represented as AllHarness-owned code.
- [ ] `CODE_SIGNING.md` contains the exact sentence “Free code signing provided by SignPath.io, certificate by SignPath Foundation”, team roles, and the privacy statement.
- [ ] Placeholder team/owner links in `CODE_SIGNING.md` have been replaced with the real GitHub team and owner links.
- [ ] All committers, reviewers, and approvers use MFA on GitHub and SignPath.
- [ ] Pull requests from non-committers and automated agents require review, especially changes to build scripts, packaging, CI, signing configuration, dependencies, and release documentation.
- [ ] The installer offers uninstallation through Windows Apps & Features and does not silently modify system configuration.
- [ ] The zero-telemetry privacy statement is accurate for the release being signed.
- [ ] The project does not include malware, potentially unwanted programs, or prohibited vulnerability-exploitation/hacking functionality.
- [ ] The project team will investigate abuse or violation reports and cooperate with SignPath Foundation root-cause analysis.

## 2. One-time SignPath setup

1. Create or open the SignPath organization for the open-source project.
2. Add the predefined **GitHub.com** trusted build system to the organization.
3. Install the SignPath GitHub App and grant it access to the canonical repository. This is required for audit-log evaluation and trusted origin metadata.
4. Create the SignPath project, set the repository URL to the canonical repository, and link the GitHub.com trusted build system.
5. Create a release signing policy whose rules require manual approval by the approver group.
6. Create the two artifact configurations below. Recommended slugs:
   - `windows-inner`
   - `windows-installer`
7. Store the GitHub secrets/variables listed in §5.
8. Run the workflow once in `unsigned` mode, then once in `signpath` mode. The first SignPath run should use a disposable pre-release tag until verification is green.

Do not use self-hosted runners for jobs leading to a SignPath open-source signing request. SignPath's GitHub trusted-build checks require GitHub-hosted runners for OSS provenance.

## 3. Artifact configuration: inner launchers

The workflow uploads `allharness.exe` and `allharnessw.exe` as one GitHub Actions artifact. `actions/upload-artifact` transports that artifact as a ZIP, so the root element is `<zip-file>` even though no application-created ZIP is submitted directly.

Register this XML as slug `windows-inner`:

```xml
<artifact-configuration xmlns="http://signpath.io/artifact-configuration/v1">
  <parameters>
    <parameter name="version" required="true" />
  </parameters>
  <zip-file>
    <pe-file-set product-name="AllHarness"
                 product-version="${version}"
                 file-version="${version}"
                 company-name="AllHarness Open Source Project"
                 copyright="AllHarness contributors"
                 original-filename="${file.name}">
      <include path="allharness.exe" min-matches="1" max-matches="1" />
      <include path="allharnessw.exe" min-matches="1" max-matches="1" />
      <for-each>
        <authenticode-sign />
      </for-each>
    </pe-file-set>
  </zip-file>
</artifact-configuration>
```

The workflow passes the `version` parameter as a JSON string using `toJSON(version)`, for example `version: "0.2.0"`.

## 4. Artifact configuration: outer installer

The installer is uploaded as a separate one-file GitHub Actions artifact, again transported as a ZIP. Register this XML as slug `windows-installer`:

```xml
<artifact-configuration xmlns="http://signpath.io/artifact-configuration/v1">
  <parameters>
    <parameter name="version" required="true" />
  </parameters>
  <zip-file>
    <pe-file path="AllHarness-Setup-${version}-x64.exe"
             product-name="AllHarness"
             product-version="${version}"
             company-name="AllHarness Open Source Project"
             copyright="AllHarness contributors">
      <authenticode-sign />
    </pe-file>
  </zip-file>
</artifact-configuration>
```

The release workflow compiles the installer through a generated copy of `allharness.iss` that fills missing Inno `VersionInfo*` directives for the release without editing the packaging source in place. Keep these values aligned with the artifact configuration:

- product name: `AllHarness`
- product version: exact release version passed as `${version}`
- company: `AllHarness Open Source Project`
- copyright: `AllHarness contributors`

If SignPath rejects the installer metadata, inspect the unsigned installer's version resource first; do not weaken the restrictions to make an incorrect binary pass. If Inno changes its version-resource behavior, update the generated release copy and the XML together.

### Inno uninstaller limitation

SignPath signs the outer installer after Inno Setup compilation. Inno's compile-time `SignTool` hook cannot practically call the asynchronous, approval-gated SignPath GitHub connector while `ISCC.exe` is running, so the generated `unins000.exe` inside the installed application directory may remain unsigned. This is an upstream packaging limitation, not hidden evidence: the strict verifier inventories it instead of excluding it. The release pipeline's required strict verification scope is the staged application tree plus the outer installer before installation. Do not claim the uninstaller is signed unless a future pipeline signs it at compile time and verifies the result.

## 5. GitHub configuration

### Required for `signpath` mode

| Kind | Name | Purpose |
|---|---|---|
| Secret | `SIGNPATH_API_TOKEN` | SignPath REST API token with submitter permission for the project/signing policy. Never echo, commit, or store it in artifacts. |
| Variable | `SIGNPATH_ORGANIZATION_ID` | SignPath organization ID. |
| Variable | `SIGNPATH_PROJECT_SLUG` | SignPath project slug. |
| Variable | `SIGNPATH_SIGNING_POLICY_SLUG` | Signing policy slug that requires manual release approval. |
| Variable | `SIGNPATH_INNER_ARTIFACT_CONFIGURATION_SLUG` | Normally `windows-inner`. |
| Variable | `SIGNPATH_INSTALLER_ARTIFACT_CONFIGURATION_SLUG` | Normally `windows-installer`. |

### Optional for `certum` fallback mode

`certum` mode is not part of the SignPath Foundation application and must never be represented as a SignPath Foundation signature. It exists for a CI-importable PFX-compatible certificate if the project later needs a temporary operational fallback:

| Kind | Name | Purpose |
|---|---|---|
| Secret | `CERTUM_PFX_BASE64` | Base64-encoded PFX for a CI-importable certificate. Prefer a dedicated CI certificate with minimum validity and rotate it on suspicion of exposure. |
| Secret | `CERTUM_PFX_PASSWORD` | Password for the PFX. It is held only in runner memory by `Import-PfxCertificate` and is not passed to `signtool` on a command line. |
| Variable | `CERTUM_TIMESTAMP_URL` | RFC 3161 timestamp URL. Defaults in the workflow to `http://time.certum.pl` when unset. |

If the Certum product issued to the project is a non-exportable cloud/hardware-backed certificate, do not convert or exfiltrate it into a PFX. Keep `certum` mode disabled and use SignPath or unsigned pre-releases instead.

## 6. Approval routine for each release

1. Confirm the tag exactly matches `pyproject.toml` `project.version` prefixed with `v`.
2. Confirm the commit is the intended release commit and all external/agent-authored changes were reviewed.
3. Inspect the workflow diff since the previous approved release, especially `release-windows.yml`, Inno compilation inputs, tests, and artifact configuration parameters.
4. Let CI build and upload the unsigned artifact; do not sign locally built files.
5. In SignPath, compare the signing request source repository, commit, workflow, artifact configuration, version parameter, and file set.
6. Approve only if all identity and provenance fields match the intended release.
7. After signing, require the workflow's verification job to pass before the GitHub Release is created.
8. Record the signing request URL in the release notes or internal release evidence.

## 7. Unsigned pre-release routine before approval

Use manual dispatch with `signing_mode=unsigned` while the application is pending. The workflow marks the release as a pre-release, skips both signing submissions, and verifies with `-AllowUnsignedLauncher`. That mode is a prototype audit, not a relaxation of the release policy: invalid signatures, bad digest algorithms on signed files, and missing timestamps on signed files still fail.

Never publish unsigned bits as a stable release and never label them as “SignPath signed”. Once approval arrives, publish a new signed patch or patchless rebuild from the same reviewed source rather than reusing a manually signed local binary.
