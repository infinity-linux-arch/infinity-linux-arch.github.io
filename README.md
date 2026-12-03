# Infinity Linux website

Website for Infinity Linux.

## Release information

The release card reads `release.json`. The GitHub Actions workflow checks the
DistroWatch listing and the SourceForge release information every 30 minutes. It uses
the newer version when SourceForge has a release that DistroWatch has not
listed yet, then commits changed metadata so GitHub Pages can publish it.

To check a newly uploaded ISO right away, open **Actions → Refresh release
information → Run workflow** after the SourceForge upload finishes. A
`SHA256SUMS` file alongside the ISO lets the updater show its SHA-256 checksum.
