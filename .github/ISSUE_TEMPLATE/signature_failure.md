---
name: Signature failure / APP API error
about: A Fanqie update invalidated the APP gateway signature, so only the first 10 chapters download
title: "[Signature failure] "
labels: bug
assignees: ''
---

## Symptoms

- [ ] The UI says "APP API unavailable (…)" and, after falling back to the web channel, only the first 10 chapters download
- [ ] Error: "chapter API returned an empty response"
- [ ] Error: "content key invalid"
- [ ] Error: "device registration failed"
- [ ] Other (please describe below)

## Book info

- Book ID / link:
- Chapter count (as shown in the UI):
- Chapter number actually reached:

## Error output

Please paste the UI message or the full output of `python core/appapi.py <book_id>`:

```text
(paste here)
```

## Environment

- OS:
- Python version (`python --version`):
- Reinstalled dependencies (`pip install -r requirements.txt`):
- Book info parses normally:

## Already tried

- [ ] Waited a few minutes and retried
- [ ] Raised `FANQIE_APP_INTERVAL` (for example to 10) and retried
- [ ] Deleted `.fanqie_device.json` and retried
- [ ] Switched network / turned off the proxy and retried

> Note: if a Fanqie update has expired the signature parameters, the constants at the top of `core/appapi.py` need to be updated.
> If you can capture the auth parameters of the new APP version, a PR is welcome.
