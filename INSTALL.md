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

The default configuration keeps 20 GB of disk free; on a smaller test machine
lower `storage.reserve_gb`.
