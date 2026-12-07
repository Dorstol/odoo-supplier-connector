#!/usr/bin/env bash
# Keeps the repo English-only outside translations: fails on Cyrillic in any other text file git would commit.
set -euo pipefail
cd "$(dirname "$0")/.."

git ls-files -z --cached --others --exclude-standard | perl -CSD -0 -ne '
chomp;
next if !-f || !-T || m{^odoo/addons/[^/]+/i18n/};
open(my $fh, "<", $_) or die "$_: $!";
local $/ = "\n";
while (my $line = <$fh>) {
    if ($line =~ /([\x{0400}-\x{04FF}]+)/) { print "$_:$.: cyrillic \"$1\"\n"; $hits++; }
}
END { $? = 1 if $hits; }
'
