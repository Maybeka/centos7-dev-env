# Target-host acceptance

Read only for production deployment/acceptance requests. For the self-contained distribution, follow `DEPLOY.md` beside the Skill entry. Verify the extracted directory, approved interpreter, intended OpenCode config hashes, first offline MCP use, and a second call reusing the private runtime. Do not run a separate installer or invent a site module. The repository's `docs/linux-host-acceptance.md` describes the smoke test and the historical external-install layout.

CCR-07 deployment acceptance closed with rc.45 on both Linux aarch64 and CentOS 7 x86_64, including SVN 1.7.14 on CentOS. Use the packaged upstream wheels on aarch64 and the packaged SVX build with system glibc 2.17 on CentOS. Do not require a private glibc or set `CCR_PYSLANG_GLIBC_ROOT` for this baseline.

Record each candidate's regression against its own archive and hosts. A candidate not rerun on one host does not reopen CCR-07, and an earlier host pass does not prove the candidate was tested there. Deployment smoke does not certify model review, native read proofs, or independent technical quality. Compare only explicitly selected config hashes; preserve failure summaries and clean temporary fixtures according to local retention policy.
