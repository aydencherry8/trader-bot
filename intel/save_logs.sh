#!/usr/bin/env bash
# Commit build logs (and features, if present) so progress is visible even if a later step dies.
git config user.name "github-actions"
git config user.email "github-actions@users.noreply.github.com"
git add -A results/ data/intel_features.csv.gz 2>/dev/null || true
git commit -m "Market intelligence build: $1 logs" || exit 0
for i in 1 2 3; do git pull --rebase -q && git push -q && exit 0; sleep 5; done
