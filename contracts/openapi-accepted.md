# Accepted breaking changes of the API

Each line under "Changes" is a change to the API's OpenAPI document that breaks its clients and was accepted as it is, instead of deprecated first (ADR 0079). The pull request that makes the change adds its line, and the review of that pull request accepts it. `task api:breaking` gives oasdiff only the lines the pull request adds, so an old line never excuses a later change.

A line gives the date, the method and the path, the change in the words of the check's report, and why it was accepted. There is an example in the contracts README.

## Changes
