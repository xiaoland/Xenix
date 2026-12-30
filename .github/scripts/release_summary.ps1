@"
## Native Release

- status: ``$env:RELEASE_JOB_STATUS``
- version: ``$env:RELEASE_VERSION``
- tag: ``$env:RELEASE_TAG``
- commit: ``$env:RELEASE_COMMIT``
- promotion PR: ``#$env:PROMOTION_PR``
- run attempt: ``$env:GITHUB_RUN_ATTEMPT``
- publication: ``$env:PUBLICATION_SECONDS s``
- visibility/final verification: ``$env:VISIBILITY_SECONDS s``
- rollback history: ``$env:ROLLBACK_HISTORY``
"@ >> $env:GITHUB_STEP_SUMMARY
