# Certificates

Put your certificate here to have nginx use it instead of the generated self-signed one:

- `fullchain.pem`: the certificate followed by its intermediates
- `privkey.pem`: the private key

Both files are ignored by git. `scripts/renew-cert.sh` gets and renews them with Let's Encrypt
when your DNS is at IONOS (see [docs/certificates.md](../docs/certificates.md)). If you put them
here another way, run `make restart` afterwards.
