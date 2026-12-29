# claude_dash

Painel GTK para acompanhar todas as sessões do Claude Code da máquina, abertas com `claude`
normal, de uma ou mais **contas**. Card **verde** = disponível, **amarelo** = trabalhando, **vermelho** = esperando você
(permissão ou pergunta), **azul** = no shell (status `shell` do próprio Claude: sessão parada num
comando de shell; ativa, não inativa). Grade de dois cards por linha; cada card traz o
título da sessão e o começo da última mensagem do Claude; o chevron no canto abre a tela de
detalhe do card (mesma cor do status, mensagem inteira selecionável, botão "Ir para a janela";
fecha com clique fora ou Esc). Clique no card (ou tecla
1-9) foca a janela do Ptyxis daquela sessão. Botão **+** (ou `n`) abre uma sessão nova numa janela do Ptyxis.
O botão de histórico (ou `e`) abre o drawer de **sessões encerradas**: transcripts sem processo
vivo, mais recentes primeiro (até 80), com filtro por título; clique retoma a sessão numa janela
nova do Ptyxis (`claude --resume <id>` na pasta original). Sessões de um comando só não aparecem.

**Contas.** Cada conta do Claude Code (pasta de config própria) ganha uma aba, com a contagem de
sessões vivas no rótulo (`Trabalho (3)`). Quando a aba que você *não* está olhando tem sessão
**esperando você** ou PR para mergear, um ponto vermelho aparece no rótulo dela. O drawer de encerradas,
a gaveta de PRs com o sininho, o botão **+** e o retomar valem para a conta da aba aberta (para conta diferente da padrão o comando sobe com
`CLAUDE_CONFIG_DIR=<pasta>`); as teclas `[` e `]` trocam de aba. Pasta ausente ou sem `sessions/` =
conta vazia, sem erro. A lista fica na constante `ACCOUNTS` no topo de `claude_dash.py`:

```python
ACCOUNTS = [
    ("Trabalho", "~/.claude"),           # comando `claude`
    ("Pessoal", "~/.claude-pessoal"),    # comando `claude-p` (CLAUDE_CONFIG_DIR=~/.claude-pessoal)
]
```

**PRs esperando merge.** O sininho no topo (ou `p`) abre a gaveta «Para mergear», irmã da de encerradas
(clique fora ou Esc fecha), com os PRs que algum chat pôs na fila com `pr-aguardar <url>` (ver abaixo),
agrupados pelo chat que pediu. Com a gaveta fechada, uma bolinha vermelha no sininho avisa que há PR
esperando. O visto na cor de destaque diz que está pronto; reticências, que falta algo (check rodando,
rascunho); apagado, que o chat foi fechado e ninguém acompanha (o ✕ tira da lista). Clique abre o
detalhe, com a seção «Confere aqui» do PR (ou o começo da descrição) e o botão de mergear.

```bash
claude-dash                 # janela GTK (também no menu do GNOME: "Claude Dash", ícone Cⁿ)
claude-dash --text          # tabela no terminal, agrupada por conta (cabeçalho "== Trabalho (2) ==")
claude-dash --shot x.png    # renderiza a janela e sai (conferência); --account <nome> escolhe a aba, --open abre o detalhe do 1º card, --drawer o drawer, --prs a gaveta de PRs, --open-pr o 1º PR, --size LxA o tamanho
```

## Como funciona

- **Status** vem de `<pasta da conta>/sessions/<pid>.json` (`~/.claude/sessions/` na conta padrão), que o próprio Claude Code (≥ 2.1.x) grava:
  `status` ∈ {`idle`, `busy`, `waiting`, `shell`}, `name`, `cwd`, `sessionId`. Sem hook.
  Sessão morta é descartada pelo `/proc/<pid>/stat` (pid + starttime).
- **Título e última mensagem** vêm do fim do transcript `<pasta da conta>/projects/<cwd>/<sessionId>.jsonl`:
  último `custom-title` (`/rename`) ou `ai-title`, e o último bloco de texto de uma linha
  `assistant` da conversa principal (subagentes, `isSidechain`, ficam de fora). Lido só quando o
  arquivo muda (cache por mtime/tamanho), sem hook.
- **Foco** usa a extensão GNOME *Activate Window By Title* via D-Bus
  (`de.lucaswerkmeister.ActivateWindowByTitle.activateBySubstring`), casando com o título que o
  Claude escreve na janela (`✳ <título> — claude`; o glifo muda com o status). Funciona com
  **uma sessão por janela** do Ptyxis, que é o uso normal. O Ptyxis só foca aba por um uuid
  interno que não sai do processo: se as sessões estiverem em abas da mesma janela, o clique
  foca a janela e avisa. (AT-SPI expõe a árvore do Ptyxis, mas sem as abas; fica como caminho
  se um dia precisar.)
- Sessão em **background** (`/bg`, `←`): vive no daemon do Claude, então **fechar o terminal não
  a encerra** e ela continua no painel, marcada "background · sem terminal" (ou "terminal anexado"
  quando há um `claude attach` vivo). Clique tenta a janela pelo nome e, se não houver, abre
  `claude attach <nome>` numa janela nova. A tela de detalhe tem o botão "Encerrar sessão"
  (`claude stop <id>`; a conversa fica salva). O host "estacionado" e a sessão `spare` do Agent
  View ficam escondidos. Também fica escondida a execução headless (`claude -p …`, `entrypoint`
  `sdk-cli`: auditoria `/doctor`, hooks, scripts): ela grava o próprio `sessions/<pid>.json` mas não
  tem terminal nem conversa para focar, e aparecia como um card "fantasma" sem título.

## PRs: `pr-aguardar`

O chat que abriu o PR decide se quer usar. Ele roda, em segundo plano:

```bash
pr-aguardar https://github.com/<dono>/<repo>/pull/<n>
```

- Enquanto a espera vive, o PR está na lista do painel e o card do chat mostra «Aguardando merge».
  Ela consulta o GitHub (`gh`) a cada 60 s, sem gastar token, e termina quando o PR é mergeado, no
  painel ou no site. O fim do comando acorda o chat com «PR mergeado… Acompanhe o rollout e siga».
- Também termina, com outro código de saída, se o PR for fechado (3), se precisar do chat (4: check
  vermelho, conflito, branch atrás onde a regra exige branch em dia) ou após 72 h (6). Assim a lista só
  tem o que depende de quem mergeia.
- O merge do painel consulta o PR de novo, recusa se entrou commit depois do que está na tela ou se
  algo deixou de estar verde, e usa `gh pr merge --merge --match-head-commit`. Quando o GitHub responde
  `BLOCKED` com tudo verde (ruleset que restringe quem atualiza a branch), acrescenta `--admin`.
- O registro fica em `~/.local/state/claude-dash/prs/` (`CLAUDE_DASH_PRS` troca a pasta, para teste), com
  a conta do chat (`CLAUDE_CONFIG_DIR` de quem rodou), que decide a aba em que o PR aparece. O painel só
  lê essa pasta; não consulta o GitHub até o clique em mergear.

## Requisitos

- GNOME em Wayland (testado no GNOME 50 / Ubuntu) e o terminal **Ptyxis**, uma sessão por janela.
- Python 3 com `python3-gi`, GTK 4 e libadwaita (`apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1`).
- Claude Code 2.1.x ou mais novo (é ele que grava `sessions/` na pasta de config).
- Para a lista de PRs: `gh` autenticado.
- Extensão GNOME *Activate Window By Title* (o `install.sh` instala pelo próprio Shell).

## Instalação

```bash
git clone https://github.com/RafaAraripeOrqss/claude-dash.git ~/Scripts/claude_dash
~/Scripts/claude_dash/install.sh
```

O script cria `~/.local/bin/claude-dash` e `~/.local/bin/pr-aguardar`, o ícone e a entrada "Claude Dash" no menu, e instala/ativa a
extensão sem precisar de logout. Rode de novo para atualizar depois de um `git pull`.

## Verificação

Para ensaiar uma segunda conta sem mexer na real, aponte a lista para uma pasta de teste (só teste;
o uso normal é editar `ACCOUNTS`): `CLAUDE_DASH_ACCOUNTS="Trabalho=$HOME/.claude;Teste=/pasta/falsa"`.

```bash
claude-dash --text
gdbus call --session --dest org.gnome.Shell --object-path /de/lucaswerkmeister/ActivateWindowByTitle \
  --method de.lucaswerkmeister.ActivateWindowByTitle.activateBySubstring "parte do título"
```

## Sync automático (dono do repo)

`sync/claude-dash-sync.path` (systemd --user) vigia a pasta; 20 s depois de qualquer mudança,
`sync/sync.sh` commita (`sync: <data>`) e faz push na main. Ativar:

```bash
ln -sfn ~/Scripts/claude_dash/sync/claude-dash-sync.{service,path} ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now claude-dash-sync.path
```
