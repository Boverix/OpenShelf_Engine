# Installation (Ubuntu Server 22.04 or later)

```bash
sudo apt install python3 python3-venv git
```

```bash
git clone https://github.com/boverix/openshelf_engine.git && cd openshelf_engine
```

Running from the checkout needs no installation: use `python3 -m openshelf`.
For an `openshelf` command (pip fetches setuptools to build):

```bash
python3 -m venv .venv && .venv/bin/pip install -e .
```

```bash
.venv/bin/openshelf init
```

## As services

```bash
sudo deploy/install.sh
```

It creates the `openshelf` user, copies the code to `/opt/openshelf`, keeps data
and `config.yaml` in `/var/lib/openshelf` and starts the web interface on
`http://127.0.0.1:8750`. Run it again after updating the code. From another
machine, use an SSH tunnel:

```bash
ssh -L 8750:127.0.0.1:8750 user@your-server
```

The default configuration keeps 20 GB of disk free; on a smaller test machine
lower `storage.reserve_gb`.
