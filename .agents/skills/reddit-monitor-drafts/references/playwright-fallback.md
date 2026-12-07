# Browser fallback

When public JSON is unavailable, use the host's supported browser or Playwright
session to read the requested community, current rules and relevant threads.
Capture thread URL, timestamp, question text, visible context and rule evidence
in the workspace. Do not treat inaccessible content as an empty successful scan.
Stop at login, access restrictions or CAPTCHA and request the required user step.
Prepare local reply drafts only; do not click Reply/Submit without an explicit
owner instruction for that exact content and destination.
