`chromium-seccomp.json` is derived from Microsoft Playwright v1.66.0:
https://github.com/microsoft/playwright/blob/v1.66.0/utils/docker/seccomp_profile.json

Playwright is Copyright Microsoft Corporation, licensed under Apache License
2.0 (see LICENSE.playwright). This copy additionally allows the `chroot`
syscall needed inside Chromium's user namespace when the container drops all
capabilities. It retains the default deny action and all other upstream rules.
