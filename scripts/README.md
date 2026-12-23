# Running a study with a Python script

This folder has one ready-made script for each algorithm. It's an alternative to the
`v6run` command: the algorithms, checks and results are the same. See
[Two ways to run a study](../README.md#two-ways-to-run-a-study) if you're not sure which
one to use.

**These scripts don't use `v6run init`.** You fill in the connection in `config.yaml`, in
this folder. You don't have to install `v6run` either; `uv` does that for you.

You need `git` and [`uv`](https://docs.astral.sh/uv/). This guide is for Linux and macOS.
On Windows, use the [`v6run` command](../README.md#install).

Steps 1 to 4 are needed only once.

## 1. Get the repository

```bash
git clone https://github.com/mdw-nl/mdw-v6-algorithms
cd mdw-v6-algorithms
```

Run all commands below from this `mdw-v6-algorithms` folder.

## 2. Fill in how to connect

```bash
cp scripts/config.example.yaml scripts/config.yaml
```

Open `scripts/config.yaml` and fill in:

| Setting | What to fill in |
|---|---|
| `server_url` | The server address including `https://`, without the port or `/api` |
| `server_port` | `443`, unless your server uses another one |
| `api_path` | `/api`, unless your server uses another one |
| `collaboration_name` | Exactly as in vantage6, including capitals |
| `initiating_org` | Your organization's name, exactly as in vantage6 |
| `private_key_path` | The **full path** to your organization's existing private key, such as `/home/you/keys/organization.pem`. A path starting with `~` doesn't work. Leave it `null` if the collaboration isn't encrypted |
| `database_label` | `default`, unless your project agreed on another one |

[Before you start](../README.md#before-you-start) says where to find these.

**Don't put your username or password in this file.** Git ignores `config.yaml`, but
editors and coding assistants can still read it.

**About the private key:** use the key your organization already has, the same one its node
uses. Never create a new one. The script compares your key with the server and stops if it
doesn't match, without changing anything. If that happens, ask your node admin for the
right key. More in
[Your organization's private key](../README.md#your-organizations-private-key).

## 3. Store your username and password

Create a file **outside** this repository, and make sure only you can read it *before* you
put the password in:

```bash
touch ~/.mdw-v6-credentials.env
chmod 600 ~/.mdw-v6-credentials.env
nano ~/.mdw-v6-credentials.env
```

Put these two lines in it, with your own vantage6 username and password. Use single quotes,
otherwise a password with a `$` in it doesn't work:

```bash
export MDW_V6_USERNAME='your-username'
export MDW_V6_PASSWORD='your-password'
```

Then load it. **You have to do this again in every new terminal:**

```bash
source ~/.mdw-v6-credentials.env
```

## 4. Check your setup

```bash
uv run python scripts/check_config.py
```

The first time takes a little longer, because `uv` installs everything. You're ready when
the last line says `All fields are filled in.` It never shows your password. It doesn't log
in yet, so a wrong password or name only shows up when you run a study.

## 5. Make your own copy of a script

Start with descriptive statistics, the simplest one:

```bash
cp scripts/run_descriptive_statistics.py scripts/my_first_study.py
```

A copy lets you keep a script for each study, and your changes don't get in the way when
you update the repository. Two rules:
- Keep it in the `scripts/` folder, otherwise it can't find its helper files.
- Don't give it the same name as an algorithm, such as `cox_regression.py`. Python then
  mixes them up.

| For | Copy this script |
|---|---|
| Counts, means, spread | `run_descriptive_statistics.py` |
| A continuous outcome | `run_linear_regression.py` |
| A yes/no outcome | `run_logistic_regression.py` |
| A count or rate | `run_poisson_regression.py` |
| A survival curve | `run_kaplan_meier.py` |
| Factors that relate to survival time | `run_cox_regression.py` |

## 6. Change the settings

Open your copy. You only change the part with names in capitals:

```python
VERSION = "0.2.0"                 # leave this as it is
ORGANIZATIONS = ["my_hospital"]   # None = every organization

STATISTICS = {
    "age": {"stats": ["mean", "std", "nrows", "nans"]},
    "sex": {"stats": ["counts"]},
}

OUTPUT = "results/my_first_study"
```

- **Replace the column names** with your own. The ones in the scripts are examples.
- **Start with only your own organization**, and add the others once it works.
- **Give each study its own `OUTPUT` folder.** Running a script again overwrites the
  results in that folder.

### Using other settings

[Algorithm settings](../README.md#algorithm-settings) explains every setting. Not all of
them are at the top of a script. Add the others inside `"params": {`, with their name in
quotes:

```python
    "params": {
        "statistics": STATISTICS,
        "filters": {"age": {"gte": 18}},   # only adults
        "min_cell_count": 10,
    },
```

The examples in that chapter are in YAML. In Python, put quotes around names and text, and
write `True`, `False` and `None` instead of `true`, `false` and `null`:

| In a study file (YAML) | In a script (Python) |
|---|---|
| `{mode: equals, positive_value: "dead"}` | `{"mode": "equals", "positive_value": "dead"}` |
| `{mode: presence, invert: true}` | `{"mode": "presence", "invert": True}` |

## 7. Run it

```bash
uv run python scripts/my_first_study.py
```

If your account uses 2FA, it asks for the code. The script first checks your settings, then
sends the study and waits up to 10 minutes for the result.

The results are in your `OUTPUT` folder. The numbers are in `result.json`:

```bash
python3 -m json.tool results/my_first_study/result.json
```

See [Reading the results](../README.md#reading-the-results) for what the files and the
status mean. Treat the results as project data: they can contain counts for each
organization. Before you use `cox_regression`, read
[What leaves an organization](../README.md#what-leaves-an-organization).

## Something goes wrong?

| What you see | What to do |
|---|---|
| `No module named 'v6run'` | Start the command with `uv run python`, not `python3` |
| `config.yaml does not exist` | Do step 2 |
| `still has 'REPLACE_ME'` | Fill in the settings it names in `scripts/config.yaml` |
| `Missing required environment variable` | Load your credentials file in this terminal, step 3 |
| `Authentication failed` | Check your username, password and 2FA code. Did you use single quotes in step 3? |
| `private_key_path (...) does not exist` | Use the full path, not one starting with `~` |
| `KeyError: 'id'` | The collaboration is probably encrypted. Fill in `private_key_path` |
| `Collaboration '...' not found; available: [...]` | Your login works. Copy the right name from the list |

For everything else, see [Troubleshooting](../README.md#troubleshooting).

## Updating

```bash
git pull
```

Then compare `VERSION` in your own scripts with the original ones, because a new release can
have new versions. Read the algorithm's `CHANGELOG.md` before you change it.

## For developers

- `_shared.py` checks the study, runs it and reports the outcome, like the `v6run` command.
- `_config_loader.py` reads `config.yaml` and the environment variables.
- Both are helpers, not scripts to run.
