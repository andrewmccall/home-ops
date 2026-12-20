#ansible

Ansible 15 (ansible-core 2.22) needs Python 3.13 or later, and community.general 14 needs
ansible-core 2.19 or later. Set up a virtualenv in this directory, then install the roles
and collections. `--force` replaces ones already installed, so a version bump in
`requirements.yaml` takes effect; without it, an older copy stays.

```sh
python3.13 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/ansible-galaxy install -r requirements.yaml --force
```

Then run a playbook:

```sh
export OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES
.venv/bin/ansible-playbook all.yaml
```

`cluster/k3s.yaml` saves the admin kubeconfig to `~/.kube/config` on the machine running
it, with the server set to `https://vecna:6443` (the first host in `master`). The file it
replaces is kept next to it as a timestamped backup.

## Drives

`disks.yaml` (role `disks`) sets up every drive Longhorn uses, from the list in
`inventory/host_vars/vecna/disks.yml`. Each data drive gets one ext4 partition, mounted at
`/mnt/<name>` by its serial number, and its path and tag in Longhorn.

- **To add a drive:** add it to the list and run `.venv/bin/ansible-playbook disks.yaml`. It
  formats only a completely blank drive and stops on anything else, so wipe a used one first.
- **A missing drive doesn't stop the host booting** (`nofail`). Its empty mount folder is
  locked (`chattr +i`), so Longhorn can't start a stand-in disk on the system drive, as it did
  for `bulk0` on 2026-12-19. k3s waits up to 30 seconds for the drives before it starts.
- **Removing a drive from the list changes nothing on the host.** Evict its volumes in Longhorn,
  remove the disk there, then the `/etc/fstab` line.
- On a new host, run it again once Flux has installed Longhorn.
- **An array** (`raid0:` in place of `device:`, a list of drives): striped into `/dev/md/<name>` with
  mdadm, recorded in `/etc/mdadm/mdadm.conf` (and the initramfs) so it assembles at boot, then
  formatted and mounted like a drive. It is created only when every drive is completely blank.
  `scratch` is one: vecna's two 240 GB SSDs, since 2026-12-20. To turn drives in Longhorn into an
  array: move their volumes off (`scripts/longhorn-move-volume.sh <pv> hdd`), evict and remove the
  disks in Longhorn, unmount them and remove their `/etc/fstab` lines, unlock (`chattr -i`) and
  remove their mount folders, `wipefs -a` the drives, then run the playbook and move the volumes back.

## SSH

The `os` role (`roles/os/tasks/ssh.yml`, tag `ssh`) writes `/etc/ssh/sshd_config.d/50-post-quantum.conf`:

- **Key exchange:** only `sntrup761x25519-sha512@openssh.com`, the hybrid post-quantum method.
  A client needs OpenSSH 8.5 or later; an older one gets "no matching key exchange method found".
- **Host key:** one ECDSA P-384 key, `/etc/ssh/ssh_host_ecdsa_p384_key`. A client that knew the
  host by its old keys is asked to accept this one:

  | Host | Fingerprint |
  |---|---|
  | vecna | `SHA256:ce2PEqNctqQnKdccw/7VUuX/bdAiQa7UnhaYJWllHHI` |
  | gond | `SHA256:5ty3gYfjVIYc5UCSmqZ+DjgjO2XPDiFQltYQlV8CxPQ` |
- **Login keys:** `bootstrap.yaml` sets `authorized_keys` for the login user to exactly the keys
  in its `ssh_authorized_keys`, ECDSA P-384, and removes any other. To log in from a new machine,
  add its public key there and run `ansible-playbook bootstrap.yaml` from a machine that can
  already log in. Root has no login keys.
