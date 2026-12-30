# Installation (Ubuntu Server 22.04 or later)

```bash
sudo apt install python3 git postgresql python3-psycopg openssl
```

```bash
git clone https://github.com/boverix/openshelf_engine.git && cd openshelf_engine
```

Running from the checkout needs no further installation. Create a database for
your user once, then initialize it:

```bash
sudo -u postgres createuser "$USER"
```

```bash
sudo -u postgres createdb -O "$USER" openshelf
```

```bash
python3 -m openshelf init
```

## As services

```bash
sudo deploy/install.sh
```

It installs PostgreSQL, tunes it for 4 GB of RAM, creates the `openshelf` user
and database, copies the code to `/opt/openshelf`, keeps data
and `config.yaml` in `/var/lib/openshelf` and starts the web interface on
`http://127.0.0.1:8750`. Run it again after updating the code. From another
machine, use an SSH tunnel:

```bash
ssh -L 8750:127.0.0.1:8750 user@your-server
```

The default configuration keeps 20 GB of disk free; on a smaller test machine
lower `storage.reserve_gb`.
