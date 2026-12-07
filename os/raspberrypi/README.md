# os

This folder contains the base stuff needed to flash a drive and bring up an OS. We start with the bare minmum config required to start cloud-init, get ansible installed, check out the ansible config and run the first boot. 

Network stuff encrupted with sops/age

``` $ sops -e --filename-override os/vars.enc.yaml os/vars.yaml > os/vars.enc.yaml ```

(from the repository root; `.sops.yaml` supplies the post-quantum recipient)
`user-pass` is the login user's password as a SHA-512 crypt hash, which `flash.sh` writes
into the image. Password login over SSH is off; the password is for the console. The
plaintext is `user-pass-plaintext`:
`sops -d --extract '["user-pass-plaintext"]' os/vars.enc.yaml`. Both were replaced on
2026-12-07 and set on gond.
