// Resolve the runner's copy of node-semver from its installed npm, never an archive.
'use strict';
const { readFileSync, realpathSync } = require('node:fs');
const { createRequire } = require('node:module');
const semver = createRequire(realpathSync(process.argv[2]))('semver');
const pairs = JSON.parse(readFileSync(0, 'utf8'));
const decisions = pairs.map(([version, range]) => {
  if (!semver.valid(version) || semver.prerelease(version) || typeof range !== 'string' ||
      !range.trim() || range.length > 1024) return null;
  // GitHub separates conjunctive bounds with commas. npm uses whitespace.
  const bounds = range.split(',').map(part => part.trim());
  if (bounds.some(part => !part) || (bounds.length > 1 && range.includes('||'))) return null;
  const expression = bounds.join(' ');
  if (expression.split('||').some(part => !part.trim()) || !semver.validRange(expression)) return null;
  return semver.satisfies(version, expression);
});
process.stdout.write(JSON.stringify(decisions));
