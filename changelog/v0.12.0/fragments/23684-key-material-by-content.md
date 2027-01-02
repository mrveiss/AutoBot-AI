---
type: security
scope: files
issue: 23684
---
The admin file browser refuses private keys and keystores by their content, not only by their file name: PEM, OpenSSH, PGP and PuTTY keys, DER keys, PKCS#12 files, and Java and KeePass keystores. Such a file is left out of the listing, and reading and downloading it is refused, also through a link. A file that cannot be read for this check is refused too. Public certificates and public keys are still served. A secret name on any link on the way to a file now counts as well (#23693). The env file names `.envrc`, `.env-production` and `.env_local` count as secrets too.
