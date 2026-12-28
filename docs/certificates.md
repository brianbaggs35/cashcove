# Certificates with IONOS DNS

`scripts/renew-cert.sh` gets a free [Let's Encrypt](https://letsencrypt.org/) certificate for your
`CASHCOVE_SERVER_NAME`, and renews it later. It uses [certbot](https://certbot.eff.org/) and the
[certbot-dns-ionos](https://github.com/helgeerbe/certbot-dns-ionos) plugin, both inside a container
it builds itself, so the computer only needs Docker. Let's Encrypt can't reach a private IP, so you
prove you own the name with a DNS record, which the plugin adds and removes through IONOS's API.

The script puts the certificate in `./certs`, and restarts Cashcove if it's still serving an older
one.

## Before you start

- The domain's DNS is at IONOS, and `CASHCOVE_SERVER_NAME` in `.env` is the name you browse to,
  such as `cashcove.example.com`.
- You have an IONOS API key. Create one as
  [IONOS describes](https://developer.hosting.ionos.com/docs/getstarted). It has two parts, a
  **prefix** and a **secret**, and the secret is shown only once.

That key can change every DNS record of your domains, so treat it like a password.

## Get a certificate

Run these in the Cashcove folder. First check the key and the DNS record against Let's Encrypt's
test servers, which changes nothing and doesn't count against Let's Encrypt's limits:

```sh
./scripts/renew-cert.sh --dry-run
```

It asks for the prefix and the secret, without showing the secret as you type, and saves them in
`.letsencrypt/ionos.ini`, which only you can read and which Git and the Docker build ignore. The
Cashcove container never sees it. Then get the real certificate:

```sh
./scripts/renew-cert.sh       # or: make cert
```

Waiting for the DNS record takes a couple of minutes. When it finishes, reload Cashcove in your
browser.

## If your certificate has expired

Run `./scripts/renew-cert.sh`. It replaces the expired certificate in `./certs`, whatever made it,
and restarts Cashcove. Browsers don't let you skip the warning for an expired certificate on
Cashcove's address (it asks them for HSTS), so renewing is the way back in. Your data isn't
affected.

## Renew automatically

Run it every day. Certbot only asks for a new certificate when the current one is close to
expiring, and the script only restarts Cashcove when there is a new one. Add a line with
`crontab -e`, using your own path:

```cron
17 3 * * * cd /home/you/cashcove && ./scripts/renew-cert.sh >> renew-cert.log 2>&1
```

The cron job uses the saved key. Run it as the same user as your first run, and with `sudo` only if
you used `sudo` then, since that user owns `.letsencrypt`. If it fails, the reason is in
`renew-cert.log` and in `.letsencrypt/logs/`. Check now and then that it still works:

```sh
openssl x509 -noout -enddate -in certs/fullchain.pem
```

## Options and settings

| Command or variable                  | What it does                                                        |
| ------------------------------------ | ------------------------------------------------------------------- |
| `--dry-run`                          | Test against Let's Encrypt's test servers without saving anything   |
| `--force`                            | Get a new certificate even if the current one isn't close to expiry |
| `IONOS_API_PREFIX`, `IONOS_API_SECRET` | Use this key and save it, instead of asking                       |
| `CASHCOVE_CERT_EMAIL`                | An address for your Let's Encrypt account (optional)                |
| `CASHCOVE_CERT_DNS_WAIT`             | Seconds to wait for the DNS record (default 120)                    |
| `CASHCOVE_CERT_ACME_SERVER`          | Another ACME server's directory URL                                 |

Set a variable for one run like this:

```sh
CASHCOVE_CERT_DNS_WAIT=600 ./scripts/renew-cert.sh
```

Don't put the IONOS key in `.env`: Docker Compose passes `.env` into the Cashcove container, which
has no need for it.

## When it doesn't work

- **IONOS refused the key.** Delete `.letsencrypt/ionos.ini` and run the script again to type the
  key anew.
- **The DNS record couldn't be found.** IONOS can take a while. Try
  `CASHCOVE_CERT_DNS_WAIT=600`.
- **"Domain not known."** The key belongs to an account that doesn't hold the domain's DNS.
- **Too many certificates or failed attempts.** Let's Encrypt
  [limits](https://letsencrypt.org/docs/rate-limits/) both. Use `--dry-run` while you're testing,
  and wait as long as the message says.
- **The browser still shows the old certificate.** Run `make restart`, then reload.

The details of each run are in `.letsencrypt/logs/letsencrypt.log`.
