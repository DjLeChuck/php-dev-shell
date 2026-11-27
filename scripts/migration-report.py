#!/usr/bin/env python3
"""Report-only migration check: move projects to the shared nixpkgs pin.

For each project directory given, the script detects how its flake gets its
nixpkgs and which PHP version it uses, works out the (minimal) change needed to
make it follow `php-dev-shell/nixpkgs`, and optionally checks that the result
still builds. It NEVER touches a project: transformed flakes are only written
to a temporary directory, where the build test runs.

Usage:
    scripts/migration-report.py [options] PROJECT_DIR...
    scripts/migration-report.py --apply [--update-lock] PROJECT_DIR...

Options:
    --scan DIR       also take every direct subdirectory of DIR that has a flake.nix
    --dev-shell P    php-dev-shell checkout used for the build test and for the
                     pin (default: the repository containing this script)
    --no-build       skip the build test (detection and proposed change only)
    --diff           append the proposed flake.nix diff of each project
    --output FILE    write the report to FILE as well as to stdout
    --apply          actually rewrite flake.nix of the projects given (explicit
                     paths only, no --scan). Refuses a project whose flake.nix or
                     flake.lock has uncommitted changes, and only writes after a
                     successful build test. Never commits.
    --update-lock    with --apply: also run `nix flake update php-dev-shell` in
                     each applied project. Refused unless the pushed GitHub HEAD
                     equals the local checkout, since the lock fetches from GitHub.
"""

import argparse
import difflib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

DEV_SHELL_DEFAULT_URL = "github:DjLeChuck/php-dev-shell"
BUILD_TIMEOUT = 1800


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


# ---------------------------------------------------------------- detection


def current_system():
    out = run(["nix", "eval", "--impure", "--raw", "--expr", "builtins.currentSystem"])
    return out.stdout.strip()


def available_php_majors(dev_shell: Path):
    """PHP attributes ('php84' ...) the shared nixpkgs actually provides."""
    expr = (
        f'let p = (builtins.getFlake "path:{dev_shell}").inputs.nixpkgs.legacyPackages.'
        f"{current_system()}; in builtins.filter (n: builtins.match \"php[0-9]+\" n != null)"
        " (builtins.attrNames p)"
    )
    out = run(["nix", "eval", "--impure", "--json", "--expr", expr])
    if out.returncode != 0:
        sys.exit(f"cannot list PHP versions from {dev_shell}:\n{out.stderr}")
    return sorted(json.loads(out.stdout))


def php_attr_to_tuple(attr: str):
    digits = attr[3:]
    return int(digits[0]), int(digits[1:])


def satisfies(constraint: str, major: int, minor: int) -> bool:
    """Tiny composer-constraint check against 'major.minor.<latest patch>'."""
    v = (major, minor, 999)

    def parse(s):
        nums = [int(x) for x in re.findall(r"\d+", s)][:3]
        return tuple(nums + [0] * (3 - len(nums))), len(nums)

    for alt in re.split(r"\s*\|\|?\s*", constraint.strip()):
        ok = True
        for tok in re.split(r"[\s,]+", alt.strip()):
            if not tok or tok == "*":
                continue
            m = re.match(r"(\^|~|>=|<=|>|<|=|==|!=)?\s*v?(.+)", tok)
            op, ver = m.group(1) or "=", m.group(2)
            if "*" in ver:
                lead = [int(x) for x in re.findall(r"\d+", ver.split("*")[0])]
                ok &= list(v[: len(lead)]) == lead
                continue
            t, n = parse(ver)
            if op == "^":
                upper = (t[0] + 1, 0, 0) if t[0] > 0 else (0, t[1] + 1, 0)
                ok &= t <= v < upper
            elif op == "~":
                upper = (t[0], t[1] + 1, 0) if n >= 3 else (t[0] + 1, 0, 0)
                ok &= t <= v < upper
            elif op == ">=":
                ok &= v >= t
            elif op == "<=":
                ok &= v <= t
            elif op == ">":
                ok &= v > t
            elif op == "<":
                ok &= v < t
            elif op in ("=", "=="):
                ok &= v[: max(n, 1)] == t[: max(n, 1)]
            elif op == "!=":
                ok &= v != t
        if ok:
            return True
    return False


def read_lock(project: Path):
    lock = project / "flake.lock"
    if not lock.exists():
        return {}
    nodes = json.loads(lock.read_text())["nodes"]
    info = {}
    for name, node in nodes.items():
        locked = node.get("locked", {})
        if locked.get("repo") == "nixpkgs":
            info["nixpkgs_rev"] = locked["rev"][:8]
            info["nixpkgs_date"] = date.fromtimestamp(locked["lastModified"]).isoformat()
        if name == "php-dev-shell":
            info["dev_shell_rev"] = locked.get("rev", "")[:8]
    return info


def classify(text: str):
    """Return (kind, details). Kinds: nophp, migrated, family, direct, plain."""
    follows = re.search(r'^\s*nixpkgs\.follows\s*=\s*"([^"]+)"', text, re.M)
    if follows:
        target = follows.group(1)
        if target == "php-dev-shell/nixpkgs":
            return "migrated", {"via": target}
        # Inherits nixpkgs from another flake (e.g. shplatform's lib/Akkalia).
        if re.search(r"shplatform|Akkalia", text):
            return "family", {"via": target}

    if not re.search(r"\bphp\d*(Packages)?\b", text) and "php-dev-shell" not in text:
        return "nophp", {}

    url = re.search(r'^\s*nixpkgs\.url\s*=\s*"[^"]*?/([^/"]+)"', text, re.M)
    details = {"branch": url.group(1) if url else "?"}
    if "php-dev-shell" in text:
        return "direct", details
    return "plain", details


def detect_flake_php(text: str):
    found = sorted(set(re.findall(r"\b(php\d{2,3})\b", text)))
    return [f for f in found if re.fullmatch(r"php\d{2,3}", f)]


def composer_php(project: Path):
    cj = project / "composer.json"
    if not cj.exists():
        return None
    try:
        return json.loads(cj.read_text()).get("require", {}).get("php")
    except json.JSONDecodeError:
        return None


# ------------------------------------------------------------ transformation


def transform(text: str, kind: str):
    """Minimal text rewrite making nixpkgs follow php-dev-shell. None = manual."""
    if kind == "direct":
        new, n = re.subn(
            r'^[ \t]*nixpkgs\.url\s*=\s*"[^"]*";[ \t]*\n', "", text, count=1, flags=re.M
        )
        if n != 1:
            return None
        pattern = re.compile(
            r'php-dev-shell\s*=\s*\{\s*url\s*=\s*("[^"]*");\s*'
            r'inputs\.nixpkgs\.follows\s*=\s*"nixpkgs";\s*\};'
        )
        m = pattern.search(new)
        if not m:
            return None
        indent = re.search(r"^([ \t]*)php-dev-shell", new[: m.end()], re.M)
        pad = indent.group(1) if indent else "    "
        repl = (
            f"php-dev-shell.url = {m.group(1)};\n"
            f'{pad}nixpkgs.follows = "php-dev-shell/nixpkgs";'
        )
        return new[: m.start()] + repl + new[m.end() :]
    if kind == "plain":
        m = re.search(r'^([ \t]*)nixpkgs\.url\s*=\s*"[^"]*";', text, re.M)
        if not m:
            return None
        pad = m.group(1)
        repl = (
            f'{pad}php-dev-shell.url = "{DEV_SHELL_DEFAULT_URL}";\n'
            f'{pad}nixpkgs.follows = "php-dev-shell/nixpkgs";'
        )
        return text[: m.start()] + repl + text[m.end() :]
    return None


def format_nix(text: str):
    if not shutil.which("nixfmt"):
        return text
    out = run(["nixfmt"], input=text)
    return out.stdout if out.returncode == 0 and out.stdout else text


# ---------------------------------------------------------------- build test


def build_test(new_text: str, project: Path, dev_shell: Path, system: str):
    """Build the transformed devShell from a temp copy. Returns (ok, detail)."""
    with tempfile.TemporaryDirectory(prefix="migration-report-") as tmp:
        tmp = Path(tmp)
        (tmp / "flake.nix").write_text(new_text)
        if (project / "flake.lock").exists():
            shutil.copy(project / "flake.lock", tmp / "flake.lock")
        common = [
            "--no-write-lock-file",
            "--override-input",
            "php-dev-shell",
            f"path:{dev_shell}",
        ]
        ref = f"path:{tmp}"
        build = run(
            ["nix", "build", "--no-link", *common, f"{ref}#devShells.{system}.default"],
            timeout=BUILD_TIMEOUT,
        )
        if build.returncode != 0:
            err = [l for l in build.stderr.splitlines() if l.strip()]
            return False, " / ".join(err[-3:])[:300]
        probe = run(
            [
                "nix", "develop", *common, ref, "-c", "bash", "-c",
                'echo "@@PHP=$(php -r "echo PHP_VERSION;")";'
                ' echo "@@COMPOSER=$(composer --version --no-ansi 2>/dev/null | head -1)"',
            ],
            timeout=BUILD_TIMEOUT,
        )
        php = re.search(r"@@PHP=(.*)", probe.stdout)
        comp = re.search(r"@@COMPOSER=Composer version (\S+)", probe.stdout)
        return True, f"PHP {php.group(1) if php else '?'} / Composer {comp.group(1) if comp else '?'}"


# --------------------------------------------------------------------- apply


def git_dirty(project: Path):
    """True when flake.nix / flake.lock have uncommitted changes (or aren't in git)."""
    top = run(["git", "-C", str(project), "rev-parse", "--is-inside-work-tree"])
    if top.returncode != 0:
        return True
    st = run(["git", "-C", str(project), "status", "--porcelain", "--", "flake.nix", "flake.lock"])
    return bool(st.stdout.strip())


def remote_matches_local(dev_shell: Path):
    local = run(["git", "-C", str(dev_shell), "rev-parse", "HEAD"]).stdout.strip()
    remote = run(["git", "ls-remote", "https://github.com/DjLeChuck/php-dev-shell.git", "HEAD"]).stdout.split()
    return bool(local) and bool(remote) and remote[0] == local


def apply_rows(rows, args):
    """Write the proposed flake.nix of each eligible project. Returns result lines."""
    results = []
    if args.update_lock and not remote_matches_local(Path(args.dev_shell)):
        sys.exit(
            "--update-lock refused: GitHub's php-dev-shell HEAD differs from the local "
            "checkout (push first), so the lock would pick up a stale pin."
        )
    for r in rows:
        name = r["name"]
        if r["kind"] not in ("direct", "plain") or not r["new_text"]:
            results.append(f"- {name} : ignoré ({KIND_LABEL[r['kind']]}, {r['action']})")
            continue
        if r["build"].startswith("ÉCHEC"):
            results.append(f"- {name} : **non appliqué**, le build de test a échoué")
            continue
        project = Path(r["path"])
        if git_dirty(project):
            results.append(
                f"- {name} : **non appliqué**, flake.nix/flake.lock modifiés non commités "
                "(ou projet hors git)"
            )
            continue
        (project / "flake.nix").write_text(r["new_text"])
        line = f"- {name} : flake.nix modifié"
        if args.update_lock:
            up = run(["nix", "flake", "update", "php-dev-shell"], cwd=project)
            line += (
                ", lock mis à jour" if up.returncode == 0
                else f", **échec de la mise à jour du lock** : {up.stderr.strip()[-200:]}"
            )
        results.append(line)
    return results


# -------------------------------------------------------------------- report

KIND_LABEL = {
    "source": "source du pin",
    "nophp": "hors PHP",
    "migrated": "déjà migré",
    "family": "famille (hérite d'un autre flake)",
    "direct": "php-dev-shell direct",
    "plain": "mkShell maison (sans php-dev-shell)",
}


def analyse(project: Path, args, available, system):
    flake = project / "flake.nix"
    text = flake.read_text()
    kind, details = classify(text)
    if project.resolve() == Path(args.dev_shell):
        kind, details = "source", {}
    row = {
        "name": project.name if project.parent.name != "lib" else f"{project.parents[1].name}/lib/{project.name}",
        "path": str(project),
        "kind": kind,
        "lock": read_lock(project),
        "details": details,
        "flake_php": detect_flake_php(text),
        "composer_php": composer_php(project),
        "action": "",
        "build": "—",
        "warnings": [],
        "diff": "",
        "new_text": None,
    }

    # PHP availability / consistency
    avail_t = [php_attr_to_tuple(a) for a in available]
    for attr in row["flake_php"]:
        if attr not in available:
            row["warnings"].append(f"{attr} absent du nixpkgs partagé (nix-phps ?)")
    cp = row["composer_php"]
    if cp:
        if not any(satisfies(cp, *t) for t in avail_t):
            row["warnings"].append(f"composer.json exige php {cp} : aucune version dans nixpkgs (nix-phps)")
        else:
            for attr in row["flake_php"]:
                if attr in available and not satisfies(cp, *php_attr_to_tuple(attr)):
                    row["warnings"].append(f"flake en {attr} mais composer.json exige php {cp}")
    if re.search(r'"\./|\./[A-Za-z_]', text.replace("./.", "")):
        row["warnings"].append("le flake référence des fichiers relatifs (build test peut échouer)")

    if kind == "nophp":
        row["action"] = "ignoré"
        return row
    if kind == "source":
        row["action"] = "—"
        row["warnings"] = []
        return row
    if kind == "migrated":
        row["action"] = "rien à faire"
        return row
    if kind == "family":
        via = details["via"]
        upstream = via.split("/")[0]
        row["action"] = (
            f"aucune modif du flake ; `nix flake update {upstream}` une fois "
            f"{upstream} migré"
        )
        if not row["lock"].get("dev_shell_rev"):
            row["warnings"].append(
                f"le lock ne contient pas php-dev-shell : {upstream} est antérieur à "
                "la bascule, la mise à jour de ce flake est le prérequis"
            )
        return row

    new = transform(text, kind)
    if new is None:
        row["action"] = "MANUEL : structure des inputs non reconnue"
        return row
    new = format_nix(new)
    row["action"] = (
        "remplacer nixpkgs.url par `nixpkgs.follows = \"php-dev-shell/nixpkgs\"`"
        if kind == "direct"
        else "ajouter l'input php-dev-shell + `nixpkgs.follows` (à terme : passer à mkDevShell)"
    )
    row["new_text"] = new
    row["diff"] = "".join(
        difflib.unified_diff(
            text.splitlines(True), new.splitlines(True),
            fromfile=f"{row['name']}/flake.nix", tofile=f"{row['name']}/flake.nix (proposé)",
        )
    )
    if not args.no_build:
        ok, detail = build_test(new, project, Path(args.dev_shell), system)
        row["build"] = ("OK — " if ok else "ÉCHEC — ") + detail
    return row


def render(rows, pin, available, args):
    out = []
    out.append("# Rapport de migration vers le pin nixpkgs partagé\n")
    out.append(f"- Pin cible : nixpkgs `{pin['rev']}` ({pin['date']}) via `{args.dev_shell}`")
    out.append(f"- Versions PHP fournies : {', '.join(available)}")
    out.append("- Mode : "
               + ("**application** sur les projets désignés" if args.apply else "**rapport seul**, aucun projet n'est modifié")
               + "\n")

    counts = {}
    for r in rows:
        counts[r["kind"]] = counts.get(r["kind"], 0) + 1
    out.append("## Synthèse\n")
    for k, n in sorted(counts.items()):
        out.append(f"- {KIND_LABEL[k]} : {n}")
    out.append("")

    out.append("## Détail\n")
    out.append("| Projet | Catégorie | PHP (flake) | composer.json | nixpkgs actuel | Action | Build |")
    out.append("|---|---|---|---|---|---|---|")
    for r in rows:
        if r["kind"] in ("nophp", "source"):
            continue
        lock = r["lock"]
        cur = (
            f"{r['details'].get('branch', r['details'].get('via', ''))} "
            f"`{lock.get('nixpkgs_rev', '?')}` ({lock.get('nixpkgs_date', '?')})"
        )
        out.append(
            f"| {r['name']} | {KIND_LABEL[r['kind']]} | {', '.join(r['flake_php']) or '—'} "
            f"| {r['composer_php'] or '—'} | {cur} | {r['action']} | {r['build']} |"
        )
    out.append("")

    warned = [r for r in rows if r["warnings"] and r["kind"] not in ("nophp", "source")]
    if warned:
        out.append("## Avertissements\n")
        for r in warned:
            for w in r["warnings"]:
                out.append(f"- **{r['name']}** : {w}")
        out.append("")

    ignored = [r["name"] for r in rows if r["kind"] == "nophp"]
    if ignored:
        out.append(f"## Ignorés (hors PHP)\n\n{', '.join(ignored)}\n")

    if args.diff:
        out.append("## Modifications proposées\n")
        for r in rows:
            if r["diff"]:
                out.append(f"```diff\n{r['diff']}```\n")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("projects", nargs="*")
    ap.add_argument("--scan")
    ap.add_argument("--dev-shell", default=str(Path(__file__).resolve().parent.parent))
    ap.add_argument("--no-build", action="store_true")
    ap.add_argument("--diff", action="store_true")
    ap.add_argument("--output")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--update-lock", action="store_true")
    args = ap.parse_args()
    args.dev_shell = str(Path(args.dev_shell).resolve())

    if args.apply and args.scan:
        sys.exit("--apply needs explicit project paths, not --scan")
    if args.update_lock and not args.apply:
        sys.exit("--update-lock only makes sense with --apply")
    if args.apply and not args.projects:
        sys.exit("--apply needs at least one explicit project path")

    paths = [Path(p).resolve() for p in args.projects]
    if args.scan:
        paths += sorted(p for p in Path(args.scan).resolve().iterdir() if (p / "flake.nix").exists())
    paths = [p for p in dict.fromkeys(paths) if (p / "flake.nix").exists()]
    if not paths:
        sys.exit("no project with a flake.nix given")

    available = available_php_majors(Path(args.dev_shell))
    system = current_system()
    lock = read_lock(Path(args.dev_shell))
    pin = {"rev": lock.get("nixpkgs_rev", "?"), "date": lock.get("nixpkgs_date", "?")}

    rows = []
    for p in paths:
        print(f"… {p.name}", file=sys.stderr)
        rows.append(analyse(p, args, available, system))

    report = render(rows, pin, available, args)
    if args.apply:
        report += "\n## Application\n\n" + "\n".join(apply_rows(rows, args)) + "\n"
    print(report)
    if args.output:
        Path(args.output).write_text(report)


if __name__ == "__main__":
    main()
