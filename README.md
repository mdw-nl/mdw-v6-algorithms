# mdw-v6-algorithms

Ready-made statistical analyses for [vantage6](https://vantage6.ai). You run them from
your own computer, with a command or with a Python script. The data stays at each
organization.

You don't have to write or change an algorithm. You only fill in settings, such as column
names, how an outcome is coded and privacy limits.

| Algorithm | Use it for |
|---|---|
| [`descriptive_statistics`](#descriptive_statistics) | Counts, means, spread and missing values per column |
| [`linear_regression`](#linear_regression) | A continuous outcome, such as blood pressure |
| [`logistic_regression`](#logistic_regression) | A yes/no outcome, such as readmitted or not |
| [`poisson_regression`](#poisson_regression) | A count or rate, such as visits per year |
| [`kaplan_meier`](#kaplan_meier) | A survival curve |
| [`cox_regression`](#cox_regression) | Which factors relate to survival time |

**On this page**

1. [How it works](#how-it-works)
2. [Two ways to run a study](#two-ways-to-run-a-study)
3. [Before you start](#before-you-start)
4. [Install](#install)
5. [Connect to your server: `v6run init`](#connect-to-your-server-v6run-init)
6. [Security: passwords, keys and 2FA](#security-passwords-keys-and-2fa)
7. [Running a study](#running-a-study)
8. [Reading the results](#reading-the-results)
9. [Algorithm settings](#algorithm-settings)
10. [Running from Python](#running-from-python)
11. [Troubleshooting](#troubleshooting)
12. [Versions and reproducibility](#versions-and-reproducibility)
13. [For node admins](#for-node-admins)
14. [For developers](#for-developers)

## How it works

```
your computer  -->  vantage6 server  -->  a node at each organization
                                          (runs the algorithm on its own data)
```

1. Your computer logs in to the server as you and sends your study.
2. Each organization's **node** runs the algorithm on its own data and returns only
   summary numbers.
3. The algorithm combines those numbers, and the result is saved on your computer.

You are only connecting to an existing network. You don't create or change a node.

## Two ways to run a study

Both ways run the same algorithms, do the same checks and save the same results. Pick one;
you don't need the other.

| | **1. The `v6run` command** (recommended) | **2. Python scripts** |
|---|---|---|
| Choose it if | You want the simplest route, or you use Windows | You prefer working in Python files |
| You need | One install command | A copy of this repository (`git clone`) |
| How to connect | `v6run init` asks you the questions | You fill in `scripts/config.yaml` |
| What to calculate | A study file (`study.yaml`) | Settings at the top of a script |
| Your password | In your computer's keychain, or typed each time | In a protected file outside the repository |
| Start here | [Install](#install) | [Running from Python](#running-from-python) |

The two don't share their connection settings. If you set up `v6run init`, the scripts
don't use it, and the other way around.

These parts are for both: [Before you start](#before-you-start),
[Reading the results](#reading-the-results), [Algorithm settings](#algorithm-settings) and
[Troubleshooting](#troubleshooting).

## Before you start

Collect these first. If your organization runs its own node, its config file (often in
`~/.config/vantage6/node/`) contains several of them.

| You need | Where to find it |
|---|---|
| Server address, port and API path | Your project lead, or `server_url`, `port` and `api_path` in the node config |
| Your vantage6 username and password | Your own account, the one you use for the vantage6 website |
| Collaboration name and your organization's name | The vantage6 website, spelled exactly the same |
| Database label | Agreed in your project, or `label` under `databases` in the node config |
| Your organization's **existing** private key, if the collaboration is encrypted | Your node admin, or `private_key` under `encryption` in the node config |

Also ask the node admins whether they have
[approved the images](#for-node-admins) of the version you're going to use.

## Install

*For the `v6run` command. Using the Python scripts? Go to
[Running from Python](#running-from-python).*

You need `git` and [`uv`](https://docs.astral.sh/uv/). You don't need Docker.

**1. Install `v6run`**

```bash
uv tool install "git+https://github.com/mdw-nl/mdw-v6-algorithms@v1.1.0#subdirectory=runner"
```

**2. Check that it works**

```bash
v6run list
```

This shows the algorithms and their versions. If the command isn't found, run
`uv tool update-shell` and open a new terminal.

**Upgrading:** run the same install command with the new version and `--force`:

```bash
uv tool install --force "git+https://github.com/mdw-nl/mdw-v6-algorithms@v<new-version>#subdirectory=runner"
```

Don't use `pip`, and don't use **v1.0.0**: it has known bugs that v1.1.0 fixes, including
one that can show patient values in error messages.

## Connect to your server: `v6run init`

Do this once for each server or collaboration:

```bash
v6run init
```

| Question | What to fill in |
|---|---|
| Profile name | A short name you make up, such as `myproject`. Use only letters, numbers and underscores. **This is not your username.** |
| Server URL | The address including `https://`, without the port or `/api` |
| Port | Press Enter for `443`, unless your server uses another one |
| API path | Press Enter for `/api`, unless your server uses another one |
| Collaboration name | Exactly as in vantage6, including capitals |
| Your organization's name | Exactly as in vantage6. This is the organization your account belongs to |
| Database label | Press Enter for `default`, unless your project agreed on another one |
| Username | Your vantage6 username |
| Path to your organization's EXISTING node private key | The **full path** to the key file, such as `/home/you/keys/organization.pem`. A path starting with `~` doesn't work. Press Enter to skip if the collaboration isn't encrypted |
| Store your password in the keychain, or ask every run? | Press Enter for `keychain`. See [Your password](#your-password) |
| Password | Your vantage6 password. You don't see anything while you type; that's normal |
| Test this profile now? | Press Enter for yes. If your account uses 2FA, it then asks for the code |

It worked if you see:

```
Test login succeeded: credentials, collaboration and organization all resolved.
```

**Need to change something later?** Run `v6run init myproject` again, or edit the profile
file. `v6run init` prints its location at the start:

| System | Profile file |
|---|---|
| Linux | `~/.config/v6run/profiles.yaml` |
| macOS | `~/Library/Application Support/v6run/profiles.yaml` |
| Windows | `%LOCALAPPDATA%\v6run\v6run\profiles.yaml` |

## Security: passwords, keys and 2FA

There are three different secrets:

| Secret | What it's for | Do you use it with `v6run`? |
|---|---|---|
| **Your password** | Logging in as yourself | Yes |
| **Private key** (a `.pem` file) | Reading encrypted results. Shared by your organization and its node | Yes, you give its location |
| **API key** | Lets a *node* log in | **No.** It stays in the node config |


### Your password

There are three ways to give `v6run` your password. (The Python scripts always use a
credentials file; see [`scripts/README.md`](scripts/README.md).)

| Method | Choose it when | Where the password is |
|---|---|---|
| **1. Keychain (recommended)** | You use your own computer | In your system's protected password store |
| **2. Ask every time** | You share the computer, or it has no keychain | Nowhere, you type it for each run |
| **3. Credentials file** | Runs have to start without you typing a password | As readable text in a file, so protect that file |

If you use more than one, `v6run` first looks for the variable from method 3, then in the
keychain, and only then asks you.

#### Method 1: keychain (recommended)

1. Run `v6run init` and press Enter at the `keychain` question.
2. Type your password.
3. Check for the message `Password stored in the OS keychain.`

That's all. `v6run` gets the password itself from now on. Your computer may ask you to
unlock the keychain.

- **You see `Falling back to password_storage: prompt`:** your computer has no usable
  keychain. This is common on servers and in WSL. You are now using method 2.
- **Your vantage6 password changed:** run `v6run init myproject` again.
- **You want to remove it:** run `v6run logout myproject`.

#### Method 2: ask every time

Type `prompt` at the keychain question. `v6run init` still asks for your password once, for
the test login, but doesn't save it. After that, every `v6run run` asks for it.

#### Method 3: credentials file

This is for Linux and macOS. Keep the file **outside** any project or Git folder. Editors
and coding assistants can read files in a project the moment you save them.

1. Choose `prompt` in `v6run init`.
2. Create the file and make sure only you can read it, *before* you put the password in:

   ```bash
   mkdir -p ~/.config/v6run
   touch ~/.config/v6run/credentials.env
   chmod 600 ~/.config/v6run/credentials.env
   nano ~/.config/v6run/credentials.env
   ```

3. Add this line. The name is `V6RUN_`, then **your profile name in capitals**, then
   `_PASSWORD`:

   ```bash
   export V6RUN_MYPROJECT_PASSWORD='your-password'
   ```

   Already have your password in another variable in the same file? Put this line below it.
   The `$` is required:

   ```bash
   export V6RUN_MYPROJECT_PASSWORD="$MY_EXISTING_VARIABLE"
   ```

4. Load the file in every new terminal before you run a study:

   ```bash
   source ~/.config/v6run/credentials.env
   v6run run study.yaml
   ```

**Does it still ask for your password?** Check whether the variable is filled, without
showing the password:

```bash
[ -n "$V6RUN_MYPROJECT_PASSWORD" ] && echo "filled" || echo "EMPTY"
```

If it says `EMPTY`:
- you didn't `source` the file in this terminal, or didn't save it
- the name doesn't match your profile: profile `heartstudy` needs
  `V6RUN_HEARTSTUDY_PASSWORD`
- the word `export` is missing

If it says `filled` but the login fails, check that you didn't forget the `$`. Never type
the password directly in a command, because it then ends up in your terminal history.

### Your organization's private key

You only need this if your collaboration uses encryption.

1. **Use the existing key.** Your organization and its node share one key. **Never create a
   new one:** the node could then no longer read its messages.
2. **Get it safely** from your node admin, not by plain email or chat. If you work on the
   computer where the node runs, you can point to the file the node already uses.
3. **Store it outside any project folder**, for example in `~/.config/v6run/keys/`.
4. **Make sure only you can read it:**

   ```bash
   chmod 600 /full/path/to/organization.pem
   ```

   ```powershell
   icacls <file> /inheritance:r /grant:r "%USERNAME%":F
   ```

5. **Give the full path** in `v6run init`.

`v6run` compares your key with the one the server knows. If they don't match, or if the
server has no key for your organization, it stops without changing anything. Ask your node
admin for the right key; don't try another one.

**Lost a laptop with the key on it?** Tell your node admin immediately, because the key may
have to be replaced.

### Two-factor authentication (2FA)

We strongly recommend turning on 2FA for your vantage6 account. You don't have to set
anything in `v6run`: it asks for the code when the server needs one. You type a code for
every run, also if your password is stored.

### What leaves an organization

Only summary numbers, never rows of patient data. There is one exception to know about:
`cox_regression` shares the exact times at which events happened, and how many. Check that
everyone involved agrees with that before you use it.

Still treat the results as project data. They can contain counts and other numbers for
each organization.

## Running a study

Start with `descriptive_statistics` on your own organization only. It's the simplest
algorithm, so if something goes wrong, it's probably the setup.

**1. Create a study file**

```bash
v6run new descriptive_statistics --profile myproject -o study.yaml
```

`--profile` is the name you chose in `v6run init`. If you leave it out, the file gets
`profile: dev`, which is a test network for developers. If `study.yaml` already exists, it
is overwritten without asking.

**2. Fill it in**

```yaml
study_format: 1                 # leave this as it is
profile: myproject              # the name you chose in `v6run init`
algorithm: descriptive_statistics
version: 0.2.0                  # filled in by `v6run new`
organizations: [my_hospital]    # leave out to include every organization
output: results/first-test      # folder for the results
params:                         # the settings of this algorithm
  statistics:
    age: {stats: [mean, std, nrows, nans]}
    sex: {stats: [counts]}
```

The lines above `params` are the same for every algorithm. What goes under `params` is
explained in [Algorithm settings](#algorithm-settings).

**3. Check it**

```bash
v6run validate study.yaml
```

This works offline and finds typing mistakes, missing settings and unknown options. It
can't see the data, so it doesn't know whether a column exists.

**4. Run it**

```bash
v6run run study.yaml
```

It waits up to 10 minutes. For a slow study, wait longer with `--wait-timeout 3600` (in
seconds). To save the results somewhere else, use `--out other-folder`.

**5. Does it work?** Remove the `organizations` line to include everyone, or list the
organizations you want.

Study files contain no secrets, so you can share them or add them to a paper. `v6run`
refuses a file with a line it doesn't know, such as `password:`.

## Reading the results

The output folder contains:

| File | What's in it |
|---|---|
| `result.json` | **The results**, plus warnings, errors and which organizations took part |
| `summary.md` | An overview of the status, participation and warnings. It doesn't show the numbers |
| `params.json` | The settings you sent |
| `run_info.json` | The exact versions that were used |

To look at the results in your terminal:

```bash
python3 -m json.tool results/first-test/result.json
```

Always check the **status** first:

| Status | Meaning |
|---|---|
| `ok` | Everything worked |
| `partial` | There is a result, but with a warning. Often an organization is missing. Read the warnings and participation before you use it |
| `error` | There is no result. The errors say why |

## Algorithm settings

These settings go under `params` in your study file. In a Python script they have the same
names and go in the script; see [Running from Python](#running-from-python).

`v6run new <algorithm>` creates a file
with all of them: required settings are empty, and optional ones are switched off with a
`#`. Remove the `#` to change one.

**You can leave out every optional setting.** The defaults are right for most studies.

### Your data

- Every organization needs the **same column names**.
- Predictors have to be **numbers**. Text such as `male`/`female` has to be turned into
  `0`/`1` in the data first.
- Survival times have to be **numbers**, such as days since diagnosis, not dates.
- In a regression or survival analysis, a patient with a missing value in one of the
  columns you use is left out.
- If one organization doesn't have a column, it is left out of that analysis. With
  `descriptive_statistics`, it is only left out for that column. The results show this.

### Settings that every algorithm has

| Setting | Default | What it does |
|---|---|---|
| `filters` | none | Use only some of the patients. See below |
| `min_organizations` | `1` | Give no result if fewer organizations can take part |
| `min_rows` | `5` | Leave out an organization with fewer usable patients. Can't be lower than 5 |
| `timeout_s` | `300` | How many seconds to wait for each organization |

`organizations` goes at the top of the study file, not under `params`.

### Choosing patients with `filters`

```yaml
params:
  filters:
    sex: "F"                     # exactly this value
    stage: ["II", "III"]         # one of these values
    age: {gte: 18, lt: 80}       # a range of numbers
```

A patient has to match **all** filters. For ranges, use `gte` (at least), `gt` (more than),
`lte` (at most) and `lt` (less than).

### Turning a column into yes/no

Logistic regression, Kaplan-Meier and Cox need a column with `1` (it happened) and `0` (it
didn't). If your column already looks like that, you don't have to do anything.

Otherwise, describe how to read it. This setting is called `outcome_representation` for
logistic regression, and `event_representation` for Kaplan-Meier and Cox:

| Your column | Setting | Result |
|---|---|---|
| Text, such as `dead` / `alive` | `{mode: equals, positive_value: "dead"}` | `dead` = 1, anything else = 0 |
| Several values that count as yes | `{mode: isin, positive_values: ["dead", "deceased"]}` | One of these = 1, anything else = 0 |
| Filled in only if it happened, such as a death date | `{mode: presence}` | Filled in = 1, empty = 0 |

- Add `invert: true` to swap 0 and 1.
- With `equals` and `isin`, a patient with an empty value is left out. With `presence`,
  empty means "didn't happen", so only use it if that's true for your data.
- Always put text in quotes. Without them, YAML reads `yes` and `no` as true and false.

### Minimum numbers per organization

An organization with too little data is left out. This protects patients and keeps results
reliable. The limits apply to **each organization separately**, not to the total.

| Algorithm | Each organization needs at least | Example with 3 predictors |
|---|---|---|
| `linear_regression`, `poisson_regression` | 10 patients × (predictors + 1) | 40 patients |
| `logistic_regression` | 10 events × (predictors + 1) | 40 patients with outcome 1 |
| `cox_regression` | 10 events × predictors | 30 events |
| `kaplan_meier` | 10 events | - |

If too many organizations are left out, first try fewer predictors. You can also lower a
limit, but agree on that with the organizations first:

| Setting | Default | Lowest allowed | Used by |
|---|---|---|---|
| `min_rows_per_parameter` | `10` | `1` | linear, Poisson |
| `min_events` | `10` | `5` | logistic, Kaplan-Meier, Cox |
| `min_events_per_parameter` | `10` | `1` | logistic, Cox |
| `min_cell_count` | `5` | `3` | descriptive statistics |

`v6run validate` doesn't check these lowest values. A value that's too low gives an error
when you run the study.

### descriptive_statistics

Describes each column separately. [All details](algorithms/descriptive_statistics/README.md)

```yaml
params:
  statistics:
    age:
      stats: [mean, std, minmax, binned_counts, nrows, nans]
      bins: [18, 40, 60, 80, 110]
    sex: {stats: [counts]}
    bmi:
      stats: [mean, std, outliers]
      inliers: [10, 80]
```

Every column needs `stats:`, also if you ask for only one thing.

| Option in `stats` | What you get | Also needed |
|---|---|---|
| `mean`, `std` | Mean and standard deviation | |
| `minmax` | Lowest and highest value, rounded for privacy | |
| `counts` | Number of patients per category | |
| `binned_counts` | Number of patients per range | `bins` |
| `nrows` | Number of patients **with** a value | |
| `nans` | Number of patients **without** a value | |
| `outliers` | Number of values outside the range you accept | `inliers` |

| Setting per column | What it does |
|---|---|
| `bins` | The borders of the ranges. `[18, 40, 60]` gives 18 to 39 and 40 to 60. Values outside are not counted |
| `inliers` | What you accept: a range such as `[10, 80]`, or a list of categories. Other values are left out of **all** statistics for that column |
| `min_cap`, `max_cap` | Limits for `minmax`, so that extreme values aren't shown |

| Other setting | Default | What it does |
|---|---|---|
| `min_cell_count` | `5` | Hide groups smaller than this |
| `max_categories` | `20` | Show at most this many categories; the rest becomes `<other>` |

Small groups are hidden. You may see a range (`lower: 20, upper: 30`),
`suppressed: true`, or `suppressed_organizations: 2`, which means that two organizations
are missing from that number. Medians and quantiles aren't available, because they can't be
calculated exactly without sharing patient data.

### linear_regression

For a continuous outcome. [All details](algorithms/linear_regression/README.md)

```yaml
params:
  predictor_cols: [age, bmi]
  outcome_col: systolic_bp
```

| Setting | Required | What it does |
|---|---|---|
| `predictor_cols` | Yes | The columns that may explain the outcome |
| `outcome_col` | Yes | The column you want to explain |
| `min_rows_per_parameter` | No | See [Minimum numbers](#minimum-numbers-per-organization) |

**Reading the result:** `estimate` is the change in the outcome when the predictor goes up
by 1.

### logistic_regression

For a yes/no outcome. [All details](algorithms/logistic_regression/README.md)

```yaml
params:
  predictor_cols: [age, bmi]
  outcome_col: vital_status
  outcome_representation: {mode: equals, positive_value: "dead"}
```

| Setting | Required | What it does |
|---|---|---|
| `predictor_cols` | Yes | The columns that may explain the outcome |
| `outcome_col` | Yes | The yes/no column |
| `outcome_representation` | If the column isn't 0/1 | See [Turning a column into yes/no](#turning-a-column-into-yesno) |
| `l1_penalty` | No (`0`) | Above 0 shrinks weak predictors towards zero, to select variables |
| `min_events`, `min_events_per_parameter` | No | See [Minimum numbers](#minimum-numbers-per-organization) |

**Reading the result:** `exp_estimate` is the odds ratio, with `exp_ci_lower` and
`exp_ci_upper` as its confidence interval.

**Using `l1_penalty`:** a higher value removes more predictors. Start small, for example
with `0.01`, and compare a few values. You get no p-values or confidence intervals. It also
takes much longer, because it needs many rounds, so add `--wait-timeout 3600`. You can leave
the `admm_...` settings alone.

### poisson_regression

For counts or rates. [All details](algorithms/poisson_regression/README.md)

```yaml
params:
  predictor_cols: [age]
  outcome_col: num_visits
  exposure_col: years_followed
```

| Setting | Required | What it does |
|---|---|---|
| `predictor_cols` | Yes | The columns that may explain the count |
| `outcome_col` | Yes | The count: 0, 1, 2 and so on |
| `exposure_col` | No | How long each patient was followed. Always above 0. Use it if that differs between patients |
| `min_rows_per_parameter` | No | See [Minimum numbers](#minimum-numbers-per-organization) |

**Reading the result:** `exp_estimate` is the rate ratio. A warning about *overdispersion*
means that the counts vary more than this model expects, so the real uncertainty is larger
than shown.

### kaplan_meier

For a survival curve. [All details](algorithms/kaplan_meier/README.md)

```yaml
params:
  time_col: days_followed
  event_col: death_date
  event_representation: {mode: presence}
  time_resolution: 30
```

| Setting | Required | What it does |
|---|---|---|
| `time_col` | Yes | Time until the event, or until the last contact. Never negative |
| `event_col` | Yes | Whether the event happened: 1 = yes, 0 = no (censored) |
| `event_representation` | If the column isn't 0/1 | See [Turning a column into yes/no](#turning-a-column-into-yesno) |
| `time_resolution` | No (`30`) | The step size of the curve, in the unit of `time_col`. At least 7 |
| `min_events` | No | See [Minimum numbers](#minimum-numbers-per-organization) |

**Use days for `time_col`.** The steps can't be smaller than 7, so with months or years the
curve gets very rough.

**Reading the result:** `curve` gives the `survival` at each point in time, with its
confidence interval. For one curve per group, run the study once per group with `filters`.

### cox_regression

For factors that relate to survival time. [All details](algorithms/cox_regression/README.md)

```yaml
params:
  time_col: days_followed
  event_col: vital_status
  event_representation: {mode: equals, positive_value: "dead"}
  predictor_cols: [age, bmi]
```

| Setting | Required | What it does |
|---|---|---|
| `time_col` | Yes | Time until the event, or until the last contact. Never negative |
| `event_col` | Yes | Whether the event happened: 1 = yes, 0 = no (censored) |
| `event_representation` | If the column isn't 0/1 | See [Turning a column into yes/no](#turning-a-column-into-yesno) |
| `predictor_cols` | Yes | The columns that may explain survival |
| `min_events`, `min_events_per_parameter` | No | See [Minimum numbers](#minimum-numbers-per-organization) |

**Reading the result:** `exp_estimate` is the hazard ratio. Above 1 means a higher risk.

**Good to know**
- This algorithm shares exact event times. See
  [What leaves an organization](#what-leaves-an-organization).
- Results can differ slightly from R or Python's `lifelines`. Those use Efron's method for
  events at the same time by default; this uses Breslow's.

### Advanced settings

Most studies never need these.

| Setting | Default | Used by | What it does |
|---|---|---|---|
| `on_node_failure` | `abort` | logistic, Poisson, Cox | If an organization fails halfway: `abort` stops, `restart_without` starts again without it |
| `max_iterations` | `25` (Cox: `10`) | logistic, Poisson, Cox | Maximum number of calculation rounds |
| `tolerance` | `1e-8` (Cox: `1e-6`) | logistic, Poisson, Cox | How precise the answer has to be before it stops |
| `risk_set_min_change` | `1` (off) | Kaplan-Meier, Cox | Extra privacy: only give new numbers after at least this many patients have left the study |
| `max_held_event_fraction` | no limit | Kaplan-Meier, Cox | Stop if the setting above affects more than this share of events (0 to 1) |
| `admm_rho`, `admm_relaxation`, `admm_max_iterations`, `admm_abs_tol`, `admm_rel_tol` | see the algorithm's README | logistic with `l1_penalty` | Fine-tuning of the L1 calculation |

## Running from Python

The `scripts/` folder has one ready-made script for each algorithm. You don't need
`v6run init` or a study file, and you don't have to install `v6run` yourself. You do need
`git` and [`uv`](https://docs.astral.sh/uv/). This is written for Linux and macOS; on
Windows, use the `v6run` command.

[**`scripts/README.md`**](scripts/README.md) explains every step. In short:

**1. Get the repository**

```bash
git clone https://github.com/mdw-nl/mdw-v6-algorithms
cd mdw-v6-algorithms
```

**2. Fill in how to connect** (once)

```bash
cp scripts/config.example.yaml scripts/config.yaml
```

Open `scripts/config.yaml` and replace every `REPLACE_ME`.

**3. Put your username and password in a file outside the repository** (once), then load
that file in every new terminal. See
[step 3 of the guide](scripts/README.md#3-store-your-username-and-password).

**4. Check your setup**

```bash
uv run python scripts/check_config.py
```

**5. Copy a script, change the settings at the top, and run it**

```bash
cp scripts/run_descriptive_statistics.py scripts/my_first_study.py
uv run python scripts/my_first_study.py
```

To start studies from your own program or notebook, see
[`runner/README.md`](runner/README.md).

## Troubleshooting

**Connecting**

| What you see | What to do |
|---|---|
| `Authentication failed` | Check your password and 2FA code. With a credentials file, also check the `$` |
| It keeps asking for your password | See [Method 3](#method-3-credentials-file), or use the keychain |
| `Collaboration '...' not found; available: [...]` | Your login works. Copy the right name from the list. The same goes for `Organization` |
| `private_key_path (...) does not exist` | Use the full path, not one starting with `~` |
| `does not match this organization's public key`, or no public key registered | **Stop.** Ask your node admin for the existing key |
| `is readable by group or others` | Run the `chmod 600` command it shows. Your study still runs |
| `Login did not complete` | 2FA isn't set up yet. Scan the QR code it shows, then try again |
| `KeyError: 'id'` right after logging in | The collaboration is probably encrypted, but you didn't fill in a private key |
| `Missing required environment variable 'MDW_V6_...'` | Python scripts: load your credentials file in this terminal |

**Running**

| What you see | What to do |
|---|---|
| It tries to connect to `localhost` | Your study file says `profile: dev`. Change it to your own profile |
| `only knows '...' version ...` | Your study file and `v6run` have different versions. Check `v6run list` |
| `MISSING_COLUMN` | That organization doesn't have the column. Check the spelling and capitals |
| `NON_NUMERIC` | The column contains text. See [Your data](#your-data) |
| `NON_BINARY` | The column has other values than 0 and 1. See [Turning a column into yes/no](#turning-a-column-into-yesno) |
| `BELOW_MIN_ROWS`, `BELOW_MIN_EVENTS` | Too little data there. See [Minimum numbers](#minimum-numbers-per-organization) |
| `QUORUM_NOT_MET` | Too few organizations could take part. The participation list says why |
| `TIMEOUT` | That node is probably offline. Ask its admin, or leave it out with `organizations` |
| An organization fails without a clear reason | Ask its node admin whether they approved the image |

## Versions and reproducibility

Each algorithm has its own version, and your study file always names one. `v6run` turns it
into one exact image, identified by a fingerprint (a *digest*), and saves that in
`run_info.json`. The same study file with the same version therefore always runs the same
code.

- **`v6run` never changes your study file.** It only tells you when there's a newer release.
  You decide when to change `version`.
- **Before you change a version**, read the `CHANGELOG.md` in the algorithm's folder. Each
  new version says whether results change.
- **Old versions are never deleted.** To run an old study again without changing your
  installation, use the release it was made with:

  ```bash
  uvx --from "git+https://github.com/mdw-nl/mdw-v6-algorithms@v<old-version>#subdirectory=runner" v6run run study.yaml
  ```

  All releases are on [the releases page](https://github.com/mdw-nl/mdw-v6-algorithms/releases).

For a real study, always install a release such as `@v1.1.0`, never a branch.

## For node admins

**Approving the images.** If your node limits which images may run, add ours to
`allowed_algorithms` in the node config and restart the node. **Every organization that
takes part has to do this**, including the one that starts the study. Choose one of these:

*Approve each version yourself (strictest).* `v6run list` shows the exact digest of each
algorithm. After a new release, the new version only runs once you've added it.

```yaml
policies:
  allowed_algorithms:
    - '^ghcr\.io/mdw-nl/mdw-v6-algorithms/cox_regression@sha256:<digest>$'
```

*Trust every release.* You do this once:

```yaml
policies:
  allowed_algorithms:
    - '^ghcr\.io/mdw-nl/mdw-v6-algorithms/[a-z0-9_]+@sha256:[0-9a-f]{64}$'
```

This also allows older releases, including v1.0.0 with its known bugs. An earlier version
of this README recommended a pattern ending in `/.*`. Please replace it, because it also
allows unreleased test images.

**Other things to know**
- The images are public, so you don't need a login to download them.
- The database label has to be the same at every organization. `default` is the default.
- You can limit who may start studies on your node with `allowed_users` and
  `allowed_organizations`, also under `policies`.
- Give researchers your organization's **existing** private key in a safe way. Never share
  the node's `api_key`.

## For developers

Adding or changing an algorithm, working on `v6core` or the runner, or using the local test
network: see [`AGENTS.md`](AGENTS.MD) (architecture, privacy rules, testing, releases) and
[`HANDOFF.md`](HANDOFF.md) (current status and known traps). Quick start:

```bash
make setup                                   # install everything (uv sync)
make data                                    # generate the synthetic test datasets
make test                                    # unit + mock-network tests
make net-up                                  # bring up the local dev network (SCENARIO=healthy by default)
make push-local IMAGE=descriptive_statistics # build and push an image to the dev network's registry
uv run v6run run examples/studies/descriptive_statistics.yaml
make smoke IMAGE=descriptive_statistics      # push-local, then run that image's example studies and check the envelopes
make net-down
```

Run `make data` before `make test`. Otherwise many tests are skipped.

Repository layout:

```
packages/v6core/     # shared building blocks every algorithm is built on
algorithms/<name>/   # one image per analysis: core.py (pure) + entrypoints.py (vantage6 shell)
runner/              # v6run: the CLI/Python API researchers use to run a study
scripts/             # one plain Python script per algorithm -- an alternative to the CLI
dev-network/         # local vantage6 network for testing images end to end
datavalgen/          # synthetic test-data schemas and generated profiles
examples/studies/    # example study files, all runnable against the dev network
docker/              # the shared base image every algorithm image builds from
```

This repository has no UI and no algorithm store, on purpose. `v6run` is the only supported
way to run these analyses.
