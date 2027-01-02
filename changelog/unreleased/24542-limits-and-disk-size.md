---
type: fix
scope: ansible
issue: 24542
---
The VM setup playbook grows the root volume only to the `vm_resources.disk_gb` of the host, not to all free space, and leaves it alone when no size is given (50 was assumed before). It never shrinks a volume, and it stops with a message when a size cannot be read or the extension fails. The standalone backend environment playbook now refuses backend memory limits that are out of order, as the backend role does.
