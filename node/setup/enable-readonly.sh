#!/bin/bash
# Turn the read-only root on (normally done by mtf-firstboot) and reboot.
exec mtf-maint ro --reboot
