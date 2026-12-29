#!/usr/bin/env python3
"""pr-aguardar — o chat que abriu um PR espera o merge por aqui, e o PR aparece no Claude Dash.

    pr-aguardar https://github.com/<dono>/<repo>/pull/<n>

É para rodar em segundo plano na sessão do Claude: enquanto espera, o PR fica na faixa «esperando seu
merge» do painel; quando termina, a saída acorda o chat. Consulta o GitHub a cada 60 s (`--intervalo`)
pelo `gh`, então vale tanto o merge feito no painel quanto o feito no site. O merge pelo painel manda um
SIGUSR1, que adianta a consulta.

Código de saída (a última linha diz o que fazer):
    0  mergeado
    3  fechado sem merge
    4  precisa do chat: check vermelho, conflito, ou branch atrás da base onde a regra exige branch em dia
    5  esta sessão já está esperando este PR
    6  passou do teto (`--teto`, 72 h) e o PR segue aberto
    1  o GitHub não respondeu na primeira consulta (URL errada, sem acesso)

Registro: um JSON por PR e sessão em ~/.local/state/claude-dash/prs/, com a conta do chat (CLAUDE_CONFIG_DIR)
e a última situação lida. Sai
quando a espera termina; se o chat fecha no meio, fica, e o painel o mostra como «chat fechado».
"""
import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
from urllib.parse import quote

PRS_DIR = os.environ.get("CLAUDE_DASH_PRS") or os.path.expanduser("~/.local/state/claude-dash/prs")
CFG = os.path.realpath(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"))  # conta do chat
URL_RE = re.compile(r"^https://github\.com/([\w.-]+)/([\w.-]+)/pull/(\d+)")
FIELDS = ("number,title,state,isDraft,baseRefName,headRefName,headRefOid,mergeable,mergeStateStatus,"
          "mergedAt,mergeCommit,statusCheckRollup,body")
CHECK_OK = {"SUCCESS", "NEUTRAL", "SKIPPED"}
SEM_CHECK_SECS = 90  # PR recém-aberto: o GitHub leva alguns segundos para criar os checks


class GitHubError(Exception):
    pass


def _gh(args, env=None):
    try:
        r = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=60, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise GitHubError(str(e)) from e
    if r.returncode:
        raise GitHubError((r.stderr or r.stdout).strip()[:300] or f"gh saiu com {r.returncode}")
    return r.stdout


def proc_start(pid):
    """starttime do /proc/<pid>/stat (campo 22); None se o processo não existe."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return None


# ----------------------------------------------------------------------------- GitHub
def _checks(rollup):
    """(vermelhos, rodando) pelo resultado mais recente de cada check."""
    last = {}
    for c in rollup or []:
        key = (c.get("workflowName"), c.get("name") or c.get("context"))
        if key not in last or (c.get("startedAt") or "") >= (last[key].get("startedAt") or ""):
            last[key] = c
    red, running = [], []
    for (_wf, name), c in last.items():
        if c.get("__typename") == "StatusContext":
            result = c.get("state")
            pending = result in ("PENDING", "EXPECTED")
        else:
            result = c.get("conclusion")
            pending = c.get("status") != "COMPLETED"
        if pending:
            running.append(name)
        elif result not in CHECK_OK:
            red.append(name)
    return red, running


def _exige_branch_em_dia(owner, repo, base, env):
    rules = json.loads(_gh(["api", f"repos/{owner}/{repo}/rules/branches/{quote(base, safe='')}"], env))
    return any(r.get("type") == "required_status_checks"
               and (r.get("parameters") or {}).get("strict_required_status_checks_policy") for r in rules)


def consultar(url, novo=False, env=None):
    """Lê o PR e resume em `situacao`: mergeado, fechado, chat (o chat conserta), espera ou pronto."""
    owner, repo, number = URL_RE.match(url).groups()
    d = json.loads(_gh(["pr", "view", url, "--json", FIELDS], env))
    pr = {"url": f"https://github.com/{owner}/{repo}/pull/{number}", "repo": repo, "number": int(number),
          "title": d["title"], "base": d["baseRefName"], "head": d["headRefName"], "sha": d["headRefOid"],
          "bloqueado": d["mergeStateStatus"] == "BLOCKED", "confere": confere_aqui(d.get("body")),
          "commit": (d.get("mergeCommit") or {}).get("oid"), "merged_at": d.get("mergedAt")}
    red, running = _checks(d.get("statusCheckRollup"))

    def situacao():
        if d["state"] == "MERGED":
            return "mergeado", ""
        if d["state"] == "CLOSED":
            return "fechado", ""
        if red:
            return "chat", "check vermelho: " + ", ".join(red)
        if d["mergeable"] == "CONFLICTING":
            return "chat", f"conflito com {pr['base']}"
        if _exige_branch_em_dia(owner, repo, pr["base"], env):
            behind = json.loads(_gh(["api", f"repos/{owner}/{repo}/compare/{quote(pr['base'], safe='')}...{pr['sha']}",
                                     "--jq", ".behind_by"], env))
            if behind:
                return "chat", f"branch {behind} commit{'s' if behind > 1 else ''} atrás de {pr['base']}"
        if d["isDraft"]:
            return "espera", "rascunho"
        if running:
            return "espera", "rodando: " + ", ".join(running)
        if d["mergeable"] != "MERGEABLE":
            return "espera", "GitHub calculando se dá para mergear"
        if not d.get("statusCheckRollup"):
            return ("espera", "esperando os checks aparecerem") if novo else ("pronto", "sem checks")
        return "pronto", "checks verdes"

    pr["situacao"], pr["motivo"] = situacao()
    return pr


def confere_aqui(body):
    """Seção «Confere aqui» do corpo do PR; sem ela, o começo do corpo."""
    body = (body or "").replace("\r\n", "\n").strip()
    m = re.search(r"^#+ *Confere aqui[^\n]*\n(.*?)(?=^#+ |\Z)", body, re.S | re.M | re.I)
    text = (m.group(1) if m else body).strip()
    return text if len(text) <= 4000 else text[:4000].rstrip() + " …"


# ----------------------------------------------------------------------------- registro
def _gravar(path, entry):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(entry, f, ensure_ascii=False)
    os.replace(tmp, path)


def apagar(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def esperando(entry):
    """A espera que gravou este registro ainda está viva?"""
    return bool(entry.get("pid")) and proc_start(entry["pid"]) == entry.get("pid_start")


def ler_registro():
    """PRs registrados, um por conta e URL: [{..., "esperas": [registro de cada sessão]}]; prontos primeiro."""
    by_pr = {}
    try:
        names = sorted(os.listdir(PRS_DIR))
    except OSError:
        return []
    for name in names:
        if not name.endswith(".json"):
            continue
        path = os.path.join(PRS_DIR, name)
        try:
            with open(path) as f:
                e = json.load(f)
            e["path"], e["viva"] = path, esperando(e)
            by_pr.setdefault((e.setdefault("cfg", CFG), e["url"]), []).append(e)
        except (OSError, ValueError, KeyError):
            continue
    out = []
    for esperas in by_pr.values():
        esperas.sort(key=lambda e: (e["viva"], e.get("visto", 0)), reverse=True)
        out.append({**esperas[0], "esperas": esperas})
    out.sort(key=lambda p: (not p["viva"], p["situacao"] != "pronto", p.get("desde", 0)))
    return out


def cutucar(entry):
    """Adianta a próxima consulta da espera (depois do merge pelo painel)."""
    if esperando(entry):
        os.kill(entry["pid"], signal.SIGUSR1)


# ----------------------------------------------------------------------------- espera
def aguardar(url, intervalo, teto):
    m = URL_RE.match(url)
    if not m:
        print(f"URL de PR do GitHub esperada, veio: {url}")
        return 1
    owner, repo, number = m.groups()
    session = os.environ.get("CLAUDE_CODE_SESSION_ID") or f"sem-sessao-{os.getppid()}"
    path = os.path.join(PRS_DIR, f"{owner}__{repo}__{number}__{session[:8]}.json")
    try:
        with open(path) as f:
            old = json.load(f)
        if esperando(old):
            print(f"Esta sessão já está esperando {url} (pid {old['pid']}).")
            return 5
    except (OSError, ValueError):
        pass
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGUSR1})
    desde = time.time()
    me = {"session_id": session, "cfg": CFG, "pid": os.getpid(), "pid_start": proc_start(os.getpid()), "desde": desde}
    first = True
    while True:
        novo = time.time() - desde < SEM_CHECK_SECS
        wait = min(intervalo, 15) if novo else intervalo
        try:
            pr = consultar(url, novo)
        except (GitHubError, ValueError, KeyError) as e:
            if first:
                print(f"Não consegui ler {url}: {e}")
                return 1
        else:
            fim = _fim(pr)
            if fim:
                apagar(path)
                print(fim[1])
                return fim[0]
            _gravar(path, {**pr, **me, "visto": time.time()})
            if first:
                print(f"Esperando o merge de {pr['url']} ({pr['title']}).", flush=True)
            first = False
        if time.time() - desde > teto:
            apagar(path)
            print(f"{url} segue aberto depois de {teto / 3600:.0f} h. Se ainda vale esperar, rode pr-aguardar de novo.")
            return 6
        signal.sigtimedwait({signal.SIGUSR1}, wait)


def _fim(pr):
    if pr["situacao"] == "mergeado":
        return 0, (f"PR mergeado: {pr['url']} ({pr['title']}) em {pr['base']}, às {pr['merged_at']}, "
                   f"commit {(pr['commit'] or '')[:12]}. Acompanhe o rollout e siga.")
    if pr["situacao"] == "fechado":
        return 3, f"PR fechado sem merge: {pr['url']} ({pr['title']}). Confirme com o usuário antes de seguir."
    if pr["situacao"] == "chat":
        return 4, (f"PR fora da fila de merge: {pr['url']} tem {pr['motivo']}. Conserte e rode pr-aguardar de novo.")
    return None


def main():
    ap = argparse.ArgumentParser(description="Espera o merge de um PR e o mostra no Claude Dash.")
    ap.add_argument("url")
    ap.add_argument("--intervalo", type=float, default=60, help="segundos entre consultas ao GitHub (60)")
    ap.add_argument("--teto", type=float, default=72, help="horas até desistir (72)")
    a = ap.parse_args()
    sys.exit(aguardar(a.url, max(5, a.intervalo), a.teto * 3600))


if __name__ == "__main__":
    main()
