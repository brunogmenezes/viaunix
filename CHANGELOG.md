# Changelog

Formato baseado em [Keep a Changelog](https://keepachangelog.com/pt-BR/) e versionamento semântico (`MAJOR.MINOR.PATCH`).
Toda modificação no ViaUnix deve ser registrada aqui **no mesmo commit** que a faz.

## [Não lançado]

## [1.2.25] - 2026-12-17

### Adicionado
- **Histórico da área de transferência nativo do GNOME (`Super+V` / `Windows+V`)** (`viaunix-base 1.0.17` + `viaunix-branding 1.0.10`):
  - Instala e habilita por padrão em todas as estações a extensão nativa **`gnome-shell-extension-gpaste`** (`GPaste@gnome-shell-extensions.gnome.org`) + `gpaste-2`, com suporte a histórico de textos e imagens na barra superior do GNOME.
  - Libera o atalho `<Super>v` do painel de notificações do GNOME (mantendo notificações em `<Super>m`) e vincula **`Windows+V` (`<Super>v`)** ao comando `/usr/bin/gpaste-client show-history` tanto via `dconf` (`04-viaunix-clipboard`) quanto automaticamente no login de usuários já existentes (`/usr/libexec/viaunix-desktop-shortcuts`).

## [1.2.24] - 2026-12-17

### Melhorado
- **Visual moderno e elegante nos avisos gráficos das estações** (`viaunix-agent 1.3.10`):
  - Nova biblioteca visual compartilhada `/usr/lib/viaunix-agent/ui_common.py` com cards flutuantes sem moldura nativa, transparência RGBA real, cantos arredondados (`18px`), sombra suave, faixa superior colorida por tipo de alerta (azul para bloqueio/acesso remoto, âmbar para reinício, coral para desligamento), logo ViaUnix e ícones vetoriais desenhados em Cairo.
  - Redesenho completo de `/usr/libexec/viaunix-action-prompt` (Bloquear / Reiniciar / Desligar) e `/usr/libexec/viaunix-remote-prompt` (Autorização de Acesso Remoto): hierarquia tipográfica limpa, card estruturado de detalhes com chip do operador, barra de progresso fluida (100ms) com contador tabular regressivo (destaque nos últimos 10s), botões modernos com estados `:hover`/`:active`, suporte a `Esc` e proteção contra `Enter` acidental.
  - Redesenho completo de `/usr/libexec/viaunix-remote-banner` (Acesso Remoto Ativo) em formato **pílula flutuante** no topo da tela com indicador luminoso pulsante em Cairo, chip do operador, cronômetro monoespaçado e botão `Encerrar` estilizado.

## [1.2.23] - 2026-12-16

### Alterado
- `viaunix-firewall` 1.0.6 (`/etc/nftables.conf`): libera permanentemente na cadeia `input` (antes do descarte de broadcast/multicast) os protocolos **MikroTik Neighbor Discovery (MNDP, UDP `5678`)** e **MAC-WinBox / MAC-Telnet (UDP `20561` entrada e retorno)** em todas as estações, permitindo descoberta em Neighbors e conexão por endereço MAC no WinBox sem precisar desativar o firewall.
- `viaunix-firewall` 1.0.6 (`DEBIAN/postinst`): ao reiniciar `nftables` durante atualização do pacote, recarrega automaticamente `/etc/viaunix/threat-ips.nft` quando presente para preservar a tabela `viaunix_threat` sem interrupção.

## [1.2.22] - 2026-12-16

### Adicionado
- **Aviso com contador de 30s para bloquear, reiniciar e desligar estações** (`viaunix-agent 1.3.9` + `manager/`):
  - Novo diálogo GTK3 `/usr/libexec/viaunix-action-prompt` exibido na tela do colaborador ao solicitar **Bloquear Tela**, **Reiniciar** ou **Desligar** pelo Manager, informando **quem solicitou** a ação e um **contador regressivo de 30s** com barra de progresso.
  - Se o usuário clicar em **Não permitir (Cancelar)** (ou fechar o aviso), a ação é **cancelada** e o Manager é notificado imediatamente em tempo real (`status=rejected`, badge **RECUSADO** no histórico, aviso no modal/toast e registro em `audit_log`).
  - Se o usuário clicar em **Permitir agora** ou **não responder em 30s**, a ação é executada normalmente (estações sem usuário logado ou em **Modo Quiosque Ponto** continuam executando imediatamente).
  - Novo endpoint `GET /api/commands/{cmd_id}` e acompanhamento ao vivo no Manager após disparar a ação.

### Melhorado
- `viaunix-agent` 1.3.8 + `scripts/build-packages.sh`: integra o aplicativo oficial **`jupiter-biometria`** (leitor biométrico USB Futronic FS80H + MAC + placa-mãe na porta 60) ao **Modo Estação de Ponto**:
  - Ao ativar o Modo Ponto (ou ao atualizar uma estação que já está em Modo Ponto), o agente instala automaticamente `jupiter-biometria` via APT (somente nas estações de ponto), libera a porta 60 do bridge de fallback (`ponto_bridge.py`) e inicia o `jupiter-biometria` em segundo plano dentro da sessão travada `viaunix-ponto-session` junto com o portal `https://ponto-v2.jupiter.com.br/` em tela cheia (habilitando ponto por **Biometria Digital Futronic** e **Facial**).
  - `scripts/build-packages.sh` publica automaticamente `build/cache/jupiter-biometria_*.deb` no repositório APT (`out/debs/`) sem aumentar o tamanho da ISO.
- `viaunix-agent` 1.3.7 + `manager/static/index.html`: acesso remoto (noVNC) em estações no **Modo Ponto (Quiosque)** agora é **autorizado automaticamente** sem exibir janela de confirmação nem barra de encerramento na tela do quiosque (detectando diretamente a sessão X11 do `openbox` de `viaunix-ponto`, mantendo senha efêmera única e auditoria completa no Manager).

### Corrigido
- `viaunix-agent` 1.3.6: ajusta o handshake `EIO=3` no bridge local do Ponto (`ponto_bridge.py`) para o padrão oficial do Socket.IO v2 (`0{handshake}` no 1º `GET` e entrega de `40` + `info_servico` no 2º `GET ?sid=...`), trata `BrokenPipeError` silenciosamente nos reloads e registra no log quando `info_servico` é entregue ao navegador.
- `viaunix-agent` 1.3.5: adiciona suporte completo a **Engine.IO v3 (`EIO=3`)** (além de `EIO=4`) e escuta dual-stack em **`127.0.0.1:60` e `[::1]:60`** no bridge local do Ponto (`/usr/lib/viaunix-agent/ponto_bridge.py`), compatível com o cliente `socket.io-client` v2 do portal `https://ponto-v2.jupiter.com.br/`.
- `viaunix-agent` 1.3.4: adiciona bridge local Socket.IO v4 em `127.0.0.1:60` (`/usr/lib/viaunix-agent/ponto_bridge.py`, ativo apenas no modo **Estação de Ponto** e sem conflitar caso já exista driver físico na porta 60) enviando o evento `info_servico` com o **MAC real da placa de rede** e `motherboard_id` da estação para o portal `https://ponto-v2.jupiter.com.br/` (preenchendo automaticamente o campo `MAC` / cookie `device_mac` e suportando batida de ponto facial).

## [1.2.21] - 2026-12-15

### Adicionado
- **Estação de Ponto (Modo Quiosque gerenciado pelo Manager)** (`manager/` + `viaunix-agent 1.3.3` + `viaunix-auth 1.1.4` + `viaunix-base 1.0.16`):
  - Novo controle no **ViaUnix Manager** (`PATCH /api/machines/{id}/kiosk`, badge **`PONTO`**, filtro **Ponto** e opção **Definir como Estação de Ponto** no menu `⋯` de cada estação, com URL configurável padrão `https://ponto-v2.jupiter.com.br/`).
  - Aplicativo dedicado `/usr/bin/viaunix-ponto` + sessão X11 travada `/usr/share/xsessions/viaunix-ponto.desktop` (`/usr/libexec/viaunix-ponto-session` com Openbox sem atalhos/menu em `/etc/viaunix/ponto-openbox.xml` e auto-respawn).
  - Ao marcar uma estação como **Ponto** no portal, o `viaunix-agent` (em até 5s ou no próximo boot) cria a conta sem privilégios `viaunix-ponto`, ativa autologin no GDM3 direto na sessão do Ponto (sem exigir login na API nem 2FA), bloqueia troca de TTY (`DontVTSwitch`/`DontZap`), aplica política endurecida do Chrome (`viaunix-kiosk.json`: sem DevTools, sem downloads, sem seletor de arquivos, sem anônimo, navegação travada em `*.jupiter.com.br` + `localhost` para leitor biométrico e câmera/microfone liberados automaticamente para ponto facial) e reinicia o GDM3.
  - Ao **desativar o Modo Ponto** no portal, o agente remove todas as travas de quiosque, desliga o autologin do GDM3 e reinicia a interface gráfica automaticamente de volta para a tela de login padrão da API ViaUnix.
  - `viaunix-auth` 1.1.4 isenta permanentemente a conta `viaunix-ponto` da API e do 2FA; `viaunix-base` 1.0.16 garante `openbox` instalado por padrão.

## [1.2.20] - 2026-12-11

### Adicionado
- `viaunix-base` 1.0.15 + `vendor/debs/navdesk_1.7.1_all.deb`: inclui **NavDesk** (`navdesk 1.7.1`) instalado por padrão em todas as estações (via APT e ISO), ao lado do **ViaRádio Ramal**.
- `scripts/empacotar-ramal.sh` + `assets/viaradio-ramal.png` + `scripts/build-packages.sh`: empacotamento automatizado do build oficial nativo Linux do **ViaRádio Ramal** (`ramal-linux.zip` / `ramal-electron-1.5.3.tar.gz`) como `viaradio-ramal 1.5.3-2` (`amd64`), substituindo a conversão anterior e integrando automaticamente `vendor/debs/*.deb` e `viaradio-ramal` na publicação APT e na geração da ISO.
- `viaunix-remote` 3.0.2: adiciona drop-in systemd `/etc/systemd/system/navdesk.service.d/10-viaunix-gdm.conf` (`DISPLAY=:1`) e liberação imediata de `xhost +SI:localuser:navdesk` na sessão gráfica ativa durante o `postinst`, garantindo funcionamento imediato do NavDesk no GDM3/X11 do ViaUnix.

### Corrigido
- `viaunix-base` 1.0.14: corrige definitivamente o bug de `/etc/resolv.conf` vazio (0 bytes) em estações instaladas via ISO/Calamares quando `systemd-resolved` está ativo — adiciona `/usr/sbin/viaunix-ensure-resolv`, o serviço `viaunix-resolv-fix.service` (antes do `systemd-resolved` no boot) e `DEBIAN/postinst` (correção imediata via APT) para vincular `/etc/resolv.conf -> ../run/systemd/resolve/stub-resolv.conf` sempre que o arquivo estiver ausente, vazio ou sem `nameserver` (preservando intacto qualquer DNS estático configurado manualmente).

## [1.2.19] - 2026-12-09

### Corrigido
- `viaunix-auth` 1.1.3: corrige o fallback de autenticação 2FA (Google Authenticator) quando a API Júpiter falha ou retorna erro:
  - Quando a API estiver indisponível (sem rede, timeout, HTTP 404/408/429/5xx ou resposta não-JSON) e o usuário já tiver 2FA configurado, o login redireciona **imediatamente** para o prompt `Verification code:` do Google Authenticator mesmo que o cache offline da senha não bata ou esteja vazio (além de continuar aceitando o código de 6 dígitos direto no campo de senha).
  - Ao errar/recusar a senha **3 vezes seguidas** (janela de 5 minutos, configurável em `TWOFA_FALLBACK_AFTER_FAILURES=3`), redireciona automaticamente para a autenticação 2FA do Google Authenticator (`Verification code:`) no login/desbloqueio — nunca liberando serviços não-login (`sudo`, `su`, `polkit-1`, `pkexec`) nem contas sem 2FA configurado.
  - Para de apagar o cache offline da senha (`cache.json`) após uma única recusa da API (evita perder o cache offline por erro de digitação ou falha temporária da API).
- `manager/security_feeds.py` + `viaunix-agent` 1.3.2: corrige o bloqueio da categoria **Conteúdo Adulto / Pornografia** (`xvideos.com`, `pornhub.com`, `xnxx.com`, `xhamster.com`, etc.):
  - Adiciona lista curada `CURATED_ADULT_DOMAINS` com prioridade no `/etc/hosts` e no `URLBlocklist` do Chrome/Firefox, exibindo na hora a tela corporativa *"Esta página foi bloqueada — Sua organização não permite que você acesse este site"* (evitando que domínios com letra X sejam cortados pelo limite alfabético e evitando `ERR_TIMED_OUT`).
  - Distribui a cota de `/etc/hosts` (até 100.000 domínios) de forma justa entre as categorias ativas e incrementa o `policy_hash` (`v3`) para sincronização automática imediata.
  - `viaunix-agent` 1.3.2 (`/usr/lib/viaunix-agent/policy.py`): grava entradas IPv4 (`0.0.0.0`) e IPv6 (`::`) no bloco gerenciado do `/etc/hosts`, evitando bypass ou timeout em redes dual-stack.
- `manager/security_feeds.py`: atualiza as URLs da base **Malware & Phishing** para `hagezi/dns-blocklists/main/wildcard/tif.mini-onlydomains.txt` (que já agrega URLhaus, ThreatFox, OpenPhish e ransomware) + `phishing.army/download/phishing_army_blocklist.txt` (ambas HTTP 200 públicas, substituindo links antigos 410/404).
- `manager/security_feeds.py`: exclui automaticamente domínios corporativos do WhatsApp (`whatsapp.com`, `whatsapp.net`, `wa.me`) e LinkedIn (`linkedin.com`, `licdn.com`) do feed `Redes Sociais` (StevenBlack), impedindo que o WhatsApp Web fique offline quando **Redes Sociais** está ativo (ainda bloqueável manualmente em *Sites bloqueados extras* se desejado).

### Melhorado
- `viaunix-agent` 1.3.1: `apt_upgrade` detecta automaticamente estado interrompido/pendente do `dpkg` (`/var/lib/dpkg/updates` ou `dpkg --audit`), executa `dpkg --configure -a --force-confnew && apt-get install -f -y` e segue automaticamente para `apt-get update && apt-get full-upgrade -y`.
- `manager/static/index.html`: corrige o estilo dos botões `radio` dentro do modal de atualização em lote (que herdavam `width: 100%`), renomeia o modal para **Atualizar Estações** e melhora o layout com cartões de resumo em 4 colunas, destaque da opção selecionada e prévia das estações elegíveis.

## [1.2.18] - 2026-12-08

### Adicionado
- `manager/` + `viaunix-agent` 1.3.0: **Políticas de Segurança & Threat Intelligence** com herança em 3 níveis (**Global → Grupo → Estação**), mantendo 100% o DNS próprio da empresa:
  - Nova aba **Segurança** no Manager (`manager/security_feeds.py`, tabela `security_policies`, endpoints `/api/security/*` e `/api/agent/policy`) com atalhos diretos em cada Grupo e no menu `⋯` de cada Estação.
  - Bases mundiais atualizadas automaticamente a cada 24h (ou sob demanda pelo botão **Atualizar bases agora**): **Malware & Phishing** (Abuse.ch URLhaus + HaGeZi TIF), **Conteúdo Adulto / Pornografia** (StevenBlack), **Apostas / Jogos de Azar**, **Redes Sociais** e **IPs Maliciosos no Firewall** (Spamhaus DROP + Abuse.ch Feodo, sempre filtrando faixas privadas/RFC1918).
  - Controles gerenciados do **Google Chrome** e **Firefox ESR**: Safe Browsing Reforçado, travamento do DNS corporativo (DoH desativado), bloqueio de downloads perigosos, bloqueio de extensões livres (com allowlist opcional), além de listas personalizadas de **Sites bloqueados** e **Sites liberados (exceções)**.
  - Aplicação automática nas estações via `viaunix-agent` 1.3.0 (`/usr/lib/viaunix-agent/policy.py`) em até 5 segundos quando o `policy_hash` muda: bloco gerenciado em `/etc/hosts`, políticas do Chrome/Firefox e tabela dedicada `nftables` (`table inet viaunix_threat`) com log `[viaunix-fw threat-in/out]` para o Graylog.

## [1.2.17] - 2026-12-08

### Adicionado
- `viaunix-branding` 1.0.9: iluminação automática de teclados gamer/LED via `Scroll Lock` (`/usr/bin/viaunix-kbd-led`, regra `udev` `90-viaunix-kbd-led.rules` e atalho GNOME `Scroll_Lock` via `03-viaunix-kbd-led` + `viaunix-desktop-shortcuts`) — acende automaticamente ao fazer login e permite ligar/desligar pela tecla `Scroll Lock` / `☼` sem ativar `Mod3` (zero interferência em atalhos ou planilhas). Atualizável via APT.
- `viaunix-base` 1.0.13: inclui `usbutils` (`lsusb`) para diagnóstico de dispositivos USB.

## [1.2.16] - 2026-12-08

### Alterado
- `viaunix-auth` 1.1.2: altera o modo padrão do 2FA para **`TWOFA_MODE=offline_only`** — a configuração do QR Code continua obrigatória no 1º login, mas no dia a dia (com a API Júpiter online) o colaborador entra apenas com **usuário e senha**. O código de 6 dígitos do Google Authenticator só é exigido quando houver **falha de comunicação com a API** (solicitado automaticamente após a senha em cache, ou aceito diretamente no campo de senha).

## [1.2.15] - 2026-12-08

### Adicionado
- `viaunix-branding` 1.0.8 + `viaunix-base` 1.0.12: inclui `gnome-shell-extension-dashtodock` por padrão e ativa **Dash to Dock** (`dash-to-dock@micxgx.gmail.com`, com `multi-monitor=true`) em todas as estações (tanto para novos usuários via `dconf` quanto para usuários existentes no login via `viaunix-desktop-shortcuts`). Atualizável via APT.
- `manager/` + `viaunix-agent` 1.2.10: novo botão **Forçar QR Code 2FA** (`force_2fa_setup`) no menu `⋯` de cada estação online, abrindo imediatamente o assistente obrigatório do Google Authenticator na sessão gráfica ativa (com opção de resetar o 2FA antes caso já esteja configurado), sem exigir logout ou reinício.

### Corrigido
- `viaunix-auth` 1.1.1: especifica `gi.require_version("Gdk", "3.0")` e `gi.require_version("GdkPixbuf", "2.0")` antes do import em `/usr/libexec/viaunix-2fa-setup`, corrigindo conflito com `Gdk 4.0` no Debian 13 que impedia a abertura do assistente obrigatório de QR Code.

## [1.2.14] - 2026-12-08

### Corrigido
- `manager/app.py`: reconcilia automaticamente comandos `apt_upgrade` presos em `running` quando o agente reinicia durante uma auto-atualização e a estação já reporta a versão atual (ou após timeout de 20 min); exibe o selo `Falha APT` apenas se a estação continuar desatualizada.
- `viaunix-agent` 1.2.8: `postinst` agenda o restart do serviço via `systemd-run --on-active=5s` quando o agente já está em execução, garantindo que o retorno `"done"` e o log completo do `apt_upgrade` sejam enviados ao Manager antes da reinicialização do processo.

### Adicionado
- `viaunix-auth` 1.1.0 + `viaunix-agent` 1.2.9 + `manager/`: autenticação em dois fatores (2FA) obrigatória com **Google Authenticator (TOTP)**:
  - **Configuração obrigatória no 1º login:** assistente fullscreen bloqueante (`/usr/libexec/viaunix-2fa-setup` via autostart GNOME) exibe QR Code + chave manual e exige validação de código de 6 dígitos para liberar o desktop (fechar/cancelar sem concluir encerra a sessão imediatamente).
  - **Isolamento seguro:** segredos armazenados em `/var/lib/viaunix-auth/totp/<usuario>` (`0600 root:root`), gerenciados por `viaunix-2fa.service` (`/run/viaunix-2fa/control.sock` autenticado via `SO_PEERCRED` do kernel), impedindo adulteração ou remoção pelo usuário comum.
  - **PAM (`viaunix-2fa` + `pam_google_authenticator.so`):** exige o código de 6 dígitos no login inicial (GDM/SSH/TTY), dispensa no desbloqueio de tela (`Super+L`, quando a sessão gráfica já está ativa) e isenta contas locais administrativas (`root`, `adm-*`).
  - **Contingência offline (falha na API):** quando há erro de comunicação/timeout com a API Júpiter, permite autenticar digitando apenas o código de 6 dígitos do Google Authenticator diretamente no campo de senha (com proteção contra reuso `DISALLOW_REUSE` e bypass único do 2º prompt PAM).
  - **Reset de 2FA auditado:** novo comando `reset_2fa` no Manager (menu `⋯` → **Resetar 2FA (Google Auth)**), no `viaunix-agent` 1.2.9 e CLI local (`viaunix-auth --reset-2fa <usuario>` / `--status-2fa`).
- `manager/`: organização de estações por **Grupos** (`machine_groups`, coluna `machines.group_id` com `ON DELETE RESTRICT`, endpoints `GET/POST/PATCH/DELETE /api/groups`, campo `group_id` em `PATCH /api/machines/{id}` e coluna `grupo` no CSV):
  - Nova aba **Grupos** para criar, editar (nome, descrição e cor) e excluir grupos com auditoria (`group_create`/`group_update`/`group_delete`).
  - Bloqueio rigoroso contra exclusão de grupos com estações associadas (validação na API retornando HTTP `409`, restrição `ON DELETE RESTRICT` no PostgreSQL e botão protegido na interface).
  - Filtro por grupo (incl. `Sem grupo`), ordenação e busca por grupo na aba **Estações**, chip colorido clicável na linha da estação e troca rápida de grupo no menu `⋯` ou no modal de Detalhes.
- `manager/`: painel de controle de versões e atualizações da frota:
  - Detecção automática da versão atual publicada do ViaUnix (`viaunix-release` no repositório APT local `/var/www/html/viaunix/apt/.../Packages`, com fallback para `VERSION` e maior versão da frota), exibida no cabeçalho e na barra de atualizações.
  - Identificação visual por estação (`vX.Y.Z ✓`, `Desatualizada · X → Y`, `Atualizando...` ou `Falha APT`), filtro **Desatualizadas** e botão rápido de 1 clique **Atualizar** diretamente na linha da estação.
  - Botão **Atualizar todas** (`POST /api/updates/upgrade-all`) para atualizar em lote todas as estações online desatualizadas (ou todas as online), evitando duplicidade quando já há `apt_upgrade` em fila/execução.
  - **Atualização automática da frota** (`GET/PUT /api/updates/settings`, tabela `app_settings` e worker em background): toggle rápido ON/OFF na tela principal + modal de configuração com frequência (5 min a 24h), janela de horário opcional, cooldown anti-loop e auditoria completa (`auto_update_config` / `cmd:apt_upgrade_auto`).

## [1.2.13] - 2026-12-05

### Corrigido
- `viaunix-agent` 1.2.7: `get_local_ip()` passa a ler o IPv4 da placa de rede física (Ethernet/Wi-Fi), ignorando interfaces VPN/virtuais (`tun*`, `ppp*`, `wg*`, `docker*`, etc.) mesmo quando a VPN redireciona o tráfego para o Manager; `get_vpn_ip()` também detecta `ppp*`/`wg*` além de `tun0`. Assim o Manager exibe o IP da placa de rede e o IP VPN separadamente.
- `manager/static/index.html`: corrige tamanho dos ícones SVG nos títulos dos modais (`.modal h3 svg`) e adiciona cópia por clique no IP VPN na coluna **Rede / IP** com legenda clara para o IP da placa.

### Alterado
- `viaunix-logging` 1.0.2: amplia filtro de ruído de desktop/Xorg no encaminhamento ao Graylog (`(II) modeset(`, `(--) modeset(`, `X11 server advertized duplicate identical modes`, `apparmor="ALLOWED"`, `DING:`, `DISCOVERY,INFO: bcast addrs` e `[session uid=`), preservando 100% dos eventos de segurança, login, `sudo`, firewall, serviços e erros reais (`(EE)`).
- `viaunix-firewall` 1.0.5: adiciona `fib daddr type { broadcast, multicast } drop` antes do `log` para descartar silenciosamente broadcast/multicast também em interfaces L3 (`tun0`/`ppp0`, como MNDP porta `5678`).
- `viaunix-logging` 1.0.1: filtra o aviso cosmético repetitivo do GNOME/Mutter (`Can't update stage views actor`) antes de encaminhar logs ao Graylog.
- `viaunix-firewall` 1.0.4: descarta silenciosamente ruído de broadcast/multicast da LAN (`meta pkttype { broadcast, multicast } drop`, após as regras de ICMPv6 ND e DHCP) antes do `log`, mantendo no Graylog apenas bloqueios `[viaunix-fw drop]` de tráfego unicast real. Atualizável via APT (sem exigir nova ISO).

## [1.2.12] - 2026-12-04

### Adicionado
- `viaunix-logging` 1.0.0 (incluído em `viaunix-base` 1.0.11): envio centralizado de logs das estações para o Graylog (`172.16.152.31` UDP `5141`) via `rsyslog` em formato RFC 5424 (`RSYSLOG_SyslogProtocol23Format`), ativando `ForwardToSyslog=yes` no `systemd-journald` (`/etc/systemd/journald.conf.d/10-viaunix-syslog.conf`), escopo `*.info` (logins `viaunix-auth`/PAM/`sudo`, firewall `viaunix-fw`, VPN, agente remoto, kernel, serviços e erros, sem debug) e fila em memória segura quando offline. Atualizável via APT (sem exigir nova ISO).

## [1.2.11] - 2026-12-03

### Corrigido
- `viaunix-gpu` 1.0.1: diferencia automaticamente placas NVIDIA modernas (Turing/Ampere/Ada/Blackwell — GTX 16xx e RTX 20xx–50xx, que recebem `nvidia-open` + `nvidia-drm.modeset=1`) de placas NVIDIA legadas/pré-Turing (como GT 210, GT 340 `GT215`, GT 610, GT 710, GT 730, GT 1030, GTX 750/9xx/10xx), evitando instalar `nvidia-open` incompatível, limpando pacotes NVIDIA quebrados e configurando `/etc/modprobe.d/viaunix-nouveau-legacy.conf` (`options nouveau noaccel=1`) + `xserver-xorg-video-nouveau` para múltiplos monitores estáveis sem travar o login. Atualizável via APT (sem exigir nova ISO).

### Adicionado
- `viaunix-base` 1.0.10: inclui `telnet` e `netcat-openbsd` (`nc`) pré-instalados para testes de conectividade TCP/portas. Atualizável via APT (sem exigir nova ISO).

## [1.2.10] - 2026-12-02

### Corrigido
- `viaunix-vpn` 1.2.3: configura preferência por IPv4 sobre IPv6 em `/etc/gai.conf` (`precedence ::ffff:0:0/96  100`, de forma idempotente no `postinst`), evitando timeouts em serviços como Google Drive (`gvfsd-google`) quando a VPN OpenVPN redireciona IPv4 via `tun0` enquanto a interface física mantém rota IPv6 sem saída. Atualizável via APT (sem exigir nova ISO).

### Adicionado
- `manager/`: gerenciamento de usuários e permissões granulares (RBAC) direto pelo painel web — nova aba **Usuários & Permissões** (tabela `portal_users` no PostgreSQL com semeadura automática de `ADMIN_USERS`, perfis **Administrador**, **Suporte TI**, **Visualizador** e **Personalizado**, controle individual de Acesso Remoto, Cofre de Senhas, Ações na Estação, Console Shell, Editar/Excluir Estações, Auditoria e Gerenciar Usuários, bloqueio imediato e auditoria completa de `user_create`/`user_update`/`user_delete`).

## [1.2.9] - 2026-12-01

### Adicionado
- `viaunix-base` 1.0.9: inclui `viaradio-ramal` (ViaRádio Ramal 1.5.3 nativo Linux) como dependência padrão para instalação automática em todas as estações via `apt full-upgrade` (requer o `.deb` publicado no repositório APT `/srv/viaunix-repo`).

## [1.2.8] - 2026-12-01

### Adicionado
- `viaunix-agent` 1.2.6 + `manager/`:
  - Barra flutuante persistente na estação acessada (`/usr/libexec/viaunix-remote-banner`) informando que o terminal está sob acesso remoto, exibindo o nome do operador de TI, cronômetro da sessão e botão **Encerrar** para o colaborador desconectar a qualquer momento (arrastável e sem roubar foco).
  - Detecção automática de múltiplos monitores via `xrandr` no acesso remoto e seletor de monitor por vez (`Monitor 1`, `Monitor 2`, ..., `Todos`, com atalhos `Alt+1`/`Alt+2`/`Alt+0` e fallback automático para estações ainda na v1.2.5) em `manager/static/vnc.html`.
  - Sincronização bidirecional de área de transferência (copiar no PC local e colar na área de trabalho remota, com botão **Colar do meu PC**, painel **Área de transf.** com `Ctrl+V` / `Ctrl+Shift+V` / digitação direta).
- `viaunix-base` 1.0.8: inclui utilitários de diagnóstico de rede pré-instalados (`traceroute`, `bind9-dnsutils` para `nslookup`/`dig` e `mtr-tiny` para `mtr`). Atualizável via APT (sem exigir nova ISO).
- `viaunix-branding` 1.0.7: exibe a barra de tarefas (`window-list`) em todos os monitores conectados por padrão (`show-on-all-monitors=true` em `01-viaunix-desktop-icons`). Atualizável via APT (sem exigir nova ISO).
- `viaunix-branding` 1.0.6: habilita por padrão a barra de tarefas no rodapé (`window-list@gnome-shell-extensions.gcampax.github.com`) via `dconf` (`01-viaunix-desktop-icons`) e no login de usuários já existentes (`viaunix-desktop-shortcuts`). Atualizável via APT (sem exigir nova ISO).
- `viaunix-branding` 1.0.5: habilita por padrão os botões **Minimizar** e **Maximizar** nas barras de título das janelas do GNOME (`/etc/dconf/db/local.d/02-viaunix-window-buttons` com `button-layout='appmenu:minimize,maximize,close'`). Atualizável via APT (sem exigir nova ISO).
- `manager/`: redesenho visual do painel web ViaUnix Manager, ordenação completa (estação, apelido, usuário, IP numérico, VPN, recursos, último contato), exclusão de estações com auditoria, apelidos/observações (`PATCH /api/machines/{id}`), console shell remoto na UI e exportação CSV do inventário.

## [1.2.7] - 2026-11-30

### Adicionado
- `viaunix-gpu` 1.0.0 (incluído em `viaunix-base` 1.0.7): suporte automático a placas de vídeo e múltiplos monitores na resolução nativa — inclui `firmware-intel-graphics`, `firmware-amd-graphics`, `firmware-linux`, `mesa-vulkan-drivers`, `libgl1-mesa-dri`, `xserver-xorg-video-amdgpu`/`ati`, e serviço `viaunix-gpu-setup.service` que detecta automaticamente GPUs NVIDIA (incluindo RTX 50xx/Blackwell), configura o repositório oficial NVIDIA para Debian 13, instala `nvidia-open` (com fallback para `nvidia-driver`) e habilita `nvidia-drm.modeset=1`. Atualizável via APT (sem exigir nova ISO) e também habilitado `non-free` em `auto/config`.

### Corrigido
- `viaunix-agent` 1.2.5: adiciona `-i` (`--ignore-inhibitors`) em `systemctl reboot -i` e `systemctl poweroff -i` para que os botões **Reiniciar** e **Desligar** do Manager não sejam bloqueados pelo `gnome-session-b` quando há usuário logado.
- `manager/static/index.html`: exibe o motivo detalhado (`s.detail`) no modal quando o acesso remoto falha tecnicamente (ex.: sessão Wayland ou nenhum usuário logado) em vez de sempre exibir "O colaborador recusou".
- Release `v1.2.7` (`VERSION`, `viaunix-release` 1.2.7, `os-release`, `issue`, `branding.desc`).

## [1.2.6] - 2026-11-30

### Corrigido
- `viaunix-remote` 3.0.1: adicionado `gdm3` em `Depends` (garante que `postinst` execute **após** o `gdm3` na montagem da ISO) e criação/patch garantido de `/etc/gdm3/daemon.conf` com `WaylandEnable=false`, evitando que estações recém-instaladas subam em Wayland/Xwayland (onde `x11vnc` falha com `X_GetImage`). Atualizável via APT (requer 1 reinício da estação para trocar de Wayland para X11).
- `viaunix-agent` 1.2.4: detecta sessão Wayland/Xwayland antes de iniciar o `x11vnc` e informa mensagem clara no log do Manager.
- Release `v1.2.6` (`VERSION`, `viaunix-release` 1.2.6, `os-release`, `issue`, `branding.desc`).

## [1.2.5] - 2026-11-30

### Corrigido
- `viaunix-agent` 1.2.3: adicionada função `find_xauthority()` que localiza automaticamente o cookie X11 real da sessão GDM3 (`/run/user/<uid>/gdm/Xauthority`, `-auth` na linha de comando do `Xorg`/`Xwayland`, processos do usuário e `/run/gdm3`), eliminando o fallback `-auth guess` que falhava com `netstat: not found` / `.Xauthority does not exist`. Atualizável via APT (sem precisar gerar nova ISO).
- Release `v1.2.5` (`VERSION`, `viaunix-release` 1.2.5, `os-release`, `issue`, `branding.desc`).

## [1.2.4] - 2026-11-30

### Corrigido
- Instalador (ISO): reescrito `viaunix-installer-network` como assistente unificado em Python 3 + GTK3 (substituindo o `zenity --radiolist` com bug no GTK4/Debian 13 e incorporando o antigo `viaunix-installer-diag` em uma única janela), corrigindo o travamento/loop ao selecionar **Cabo de rede (Ethernet)** e clicar em **OK**; adicionados `python3-gi` e `gir1.2-gtk-3.0` explicitamente à lista da ISO e `chmod +x` garantido em `scripts/build.sh`. Exige gerar ISO nova.
- Release `v1.2.4` (`VERSION`, `viaunix-release` 1.2.4, `os-release`, `issue`, `branding.desc`).

## [1.2.3] - 2026-11-26

### Corrigido
- Instalador (ISO): ajuste adaptativo de vídeo/DPI (`viaunix-installer-display`) e layout compacto do Calamares (`windowExpanding: noexpand`, `windowSize: 780px,500px`, `stylesheet.qss`, `welcome.png` 180×180, Openbox centralizado com barra de título arrastável + `Alt+arrastar` sem minimizar e sem maximizar) garantindo que todas as telas e o botão final **Instalar** fiquem sempre visíveis mesmo em placas de vídeo sem driver dedicado (800×600 / 640×480) ou com EDID/DPI anômalo; incluídos `firmware-amd-graphics` e `firmware-nvidia-graphics` na ISO. Exige gerar ISO nova.
- Release `v1.2.3` (`VERSION`, `viaunix-release` 1.2.3, `os-release`, `issue`, `branding.desc`).

## [1.2.2] - 2026-11-26

### Corrigido
- `viaunix-agent` 1.2.2: executa `x11vnc` como o próprio usuário logado (`runuser -u <usuario> -- /usr/bin/env ...`) com `-auth guess` como fallback (corrige falha de cookie X11 em estações onde `XAUTHORITY` não era acessível como `root`).
- Release `v1.2.2` (`VERSION`, `viaunix-release` 1.2.2, `os-release`, `issue`, `branding.desc`).

## [1.2.1] - 2026-11-26

### Corrigido
- `viaunix-agent` 1.2.1: adiciona `-noshm -no6` no `x11vnc` (corrige erro `X_ShmAttach` ao capturar a tela do usuário) e `KillMode=process` no `viaunix-agent.service` (impede que o botão **Atualizar** do portal interrompa o `dpkg` ao atualizar o próprio agente).
- Release `v1.2.1` (`VERSION`, `viaunix-release` 1.2.1, `os-release`, `issue`, `branding.desc`).

## [1.2.0] - 2026-11-26

### Alterado
- **Acesso remoto nativo embutido no ViaUnix Manager (noVNC):** removido o RustDesk (`viaunix-remote` 3.0.0 instala apenas `x11vnc` e desativa `rustdesk`/`meshagent`); `viaunix-agent` 1.2.0 sobe `x11vnc` efêmero em `127.0.0.1` + túnel WebSocket reverso (`viaunix-vnc-tunnel`) na porta `8088` após autorização do colaborador; `manager/app.py` faz o relay WebSocket `/ws/vnc/*` e serve `/novnc` + `vnc.html` direto no navegador (zero app no PC do suporte, zero IP/chave/senha manual, auditoria completa de conexão e desconexão).
- Release `v1.2.0` (`VERSION`, `viaunix-release` 1.2.0, `os-release`, `issue`, `branding.desc`).

## [1.1.3] - 2026-11-26

### Corrigido
- `viaunix-remote` 2.0.2: `viaunix-rustdesk-apply` agora grava `RustDesk2.toml` também em todos os `/home/*` já existentes (com `chown` para o usuário), resolvendo o erro `target device is offline or does not exist` ao conectar via RustDesk.
- Release `v1.1.3` (`VERSION`, `viaunix-release` 1.1.3, `os-release`, `issue`, `branding.desc`).

## [1.1.2] - 2026-11-26

### Corrigido
- `viaunix-agent` 1.1.2: injeta `DISPLAY`/`XAUTHORITY`/`WAYLAND_DISPLAY` via `/usr/bin/env` após o `runuser` (que limpava essas variáveis por padrão), corrige `gi.require_version("Gdk", "3.0")` no `viaunix-remote-prompt` e registra as últimas linhas do `stderr` na auditoria.
- Release `v1.1.2` (`VERSION`, `viaunix-release` 1.1.2, `os-release`, `issue`, `branding.desc`).

## [1.1.1] - 2026-11-26

### Corrigido
- `viaunix-agent` 1.1.1: extrai `DISPLAY`, `WAYLAND_DISPLAY`, `XAUTHORITY`, `DBUS_SESSION_BUS_ADDRESS` e `HOME` diretamente do `/proc/<pid>/environ` do `gnome-shell` do colaborador logado (garante a exibição da janela GTK3 de autorização de acesso remoto) e registra eventuais erros no `journalctl -u viaunix-agent`.
- Release `v1.1.1` (`VERSION`, `viaunix-release` 1.1.1, `os-release`, `issue`, `branding.desc`).

## [1.1.0] - 2026-11-26

### Alterado
- **ViaUnix Manager (`manager/`):** visual totalmente renovado (sem `alert`/`confirm` nativos — toasts + modais customizados, barras de CPU/RAM/disco, filtros Online/Offline/VPN, cabeçalhos de segurança HTTP, rate-limit no login, aba **Sessões Remotas** e exportação **CSV** da auditoria).
- **Acesso remoto (`viaunix-remote` 2.0.0 + `viaunix-agent` 1.1.0):** substituído MeshCentral por **RustDesk self-hosted** no `172.16.152.2` (`scripts/rustdesk-server-setup.sh`, `scripts/baixar-rustdesk.sh`, `scripts/rustdesk-configurar.sh`) com fluxo de **autorização explícita na tela do colaborador** (`viaunix-remote-prompt`), senha temporária única criptografada (AES-256-GCM), revogação ao encerrar e log completo em `remote_sessions` + `audit_log`.
- **`viaunix-agent` 1.1.0:** heartbeat reduzido para **5s** (resposta rápida) com telemetria de IP da VPN (`tun0`) e ID RustDesk.
- Release `v1.1.0` (`VERSION`, `viaunix-release` 1.1.0, `os-release`, `issue`, `branding.desc`).

## [1.0.5] - 2026-11-26

### Adicionado
- Instalador (ISO): tela de **Diagnóstico Rápido de Rede** (`viaunix-installer-diag`) após escolher Cabo/Wi-Fi, testando `ping jupiter.com.br`, `ping vpn.jupiter.com.br` e `ping 8.8.8.8` com check verde (`✔`) / X vermelho (`✖`) em tempo real antes de abrir o Calamares; incluído `iputils-ping` na ISO.
- Release `v1.0.5` (`VERSION`, `viaunix-release` 1.0.5, `os-release`, `issue`, `branding.desc`).

## [1.0.4] - 2026-11-26

### Corrigido
- `viaunix-vpn` 1.2.2: campos de Usuário, Senha e botão **Conectar VPN** embutidos diretamente no menu dropdown da extensão GNOME Shell (elimina falha de `ModalDialog` no GDM 48 / GJS).
- Release `v1.0.4` (`VERSION`, `viaunix-release` 1.0.4, `os-release`, `issue`, `branding.desc`).

## [1.0.3] - 2026-11-26

### Corrigido
- `viaunix-vpn` 1.2.0 + `viaunix-branding` 1.0.4: substituído o autostart externo no GDM (ocultado pelo compositor do GNOME 48) por uma extensão nativa do GNOME Shell (`viaunix-vpn@viaunix.local`) com `"session-modes": ["gdm", "unlock-dialog", "user"]`, exibindo o menu **VPN** diretamente na barra superior da tela de login (GDM), da tela de bloqueio e do desktop.
- Release `v1.0.3` (`VERSION`, `viaunix-release` 1.0.3, `os-release`, `issue`, `branding.desc`).

## [1.0.2] - 2026-11-26

### Adicionado
- `viaunix-vpn` 1.1.0: barra flutuante **Conectar VPN** diretamente na tela de login do GDM (`/usr/share/gdm/greeter/autostart/viaunix-vpn-greeter.desktop` + `/usr/libexec/viaunix-vpn-gui`) e aplicativo **ViaUnix VPN** no menu do GNOME, com botão Conectar/Desconectar, status em tempo real (`tun0`) e permissão restrita em `/etc/sudoers.d/viaunix-vpn` (`440`). Atualiza também VMs já instaladas via APT.
- `build-packages.sh`: ajusta permissão `440` em `etc/sudoers.d/*` e exibe aviso explícito se o perfil `.ovpn` não estiver presente antes do build da ISO.
- Release `v1.0.2` (`VERSION`, `viaunix-release` 1.0.2, `os-release`, `issue`, `branding.desc`).

## [1.0.1] - 2026-11-26

### Adicionado (versionamento)
- Arquivo `VERSION` (`1.0.1`) como fonte única de versão: gera `viaunix-1.0.1-amd64.hybrid.iso` + `.sha256` automaticamente e atualiza `viaunix-release` (`1.0.1`), `os-release`, `issue` e Calamares (`branding.desc`). Tag Git `v1.0.1`.

### Corrigido
- Instalador (ISO): removido pipe `zenity --progress` (travava em GTK4/Debian 13) e flags `QT_XCB_GL_INTEGRATION`/`QSG_RHI_BACKEND` que bloqueavam o Calamares após o assistente de rede; erros do Calamares agora exibem alerta antes do reboot. Exige gerar ISO nova.
- Instalador (ISO): substituído `matchbox-window-manager` por `openbox` travado (`/etc/viaunix/openbox-installer.xml`) + `QT_XCB_GL_INTEGRATION=none` (corrige congelamento e rastros pretos nos diálogos modais `Particionando...` do Calamares) e adicionado `partition.conf` com `Formatar o disco` pré-selecionado. Exige gerar ISO nova.
- `viaunix-firewall` 1.0.3: `/etc/nftables.conf` deixa de ser *conffile* (conflitava com o desvio do `nftables` e gerava a pergunta "Deleted since installation" no `apt upgrade`). O firewall é agora sempre reaplicado nas atualizações.
- MeshCentral: alterado para `WANonly: true` / `LANonly: false` (em modo LAN o agente gerava `MeshServer=local` via multicast e não alcançava o servidor através de NAT/VLAN/VPN).
- MeshCentral + `viaunix-remote` 1.0.4: configura `agentPort: 8091` com TLS nativo (`agentPortTls: true`) para o `meshagent` (que exige `wss://`), mantendo a interface web em HTTP na `8090` (`tlsOffload: true`).
- `viaunix-remote` 1.0.2: executa `meshinstall.sh` com `bash` (usava `sh`/dash e falhava em `[[`) e ajusta `wss://` para `ws://` no `meshagent.msh` quando `MESHCENTRAL_URL` é `http://`.
- MeshCentral: habilitado `tlsOffload: true` (`http://172.16.152.2:8090`) porque o firewall/IPS da rede derruba handshakes TLS por IP (sem SNI) em portas altas.
- `viaunix-branding` 1.0.3: corrige tela de login GDM no Debian 13 (grava também em `/usr/share/gdm/dconf/99-viaunix-settings`, atualiza `/etc/gdm3/greeter.dconf-defaults`, roda `generate-config`/`dconf compile` e adiciona fallback `dpkg-divert` no `viaunix-gdm-theme`).
- `viaunix-firewall` 1.0.2: corrige `nftables.conf` com LF puro (CRLF impedia o `nftables` de iniciar), valida sintaxe mostrando erro e reinicia o serviço; `build-packages.sh` remove `\r` de todos os arquivos de texto dos pacotes.
- `viaunix-provision` 1.0.0 (`viaunix-base` 1.0.3): empacotado como `.deb` para rodar também em VMs já instaladas via `apt full-upgrade`, gerando credenciais aleatórias, enviando ao `172.16.152.2:8088` e travando contas `sudo` antigas somente após confirmação do servidor.
- `viaunix-auth` 1.0.2: usa caminho absoluto `/usr/sbin/useradd` e `PATH` explícito (no contexto do GDM/PAM, `/usr/sbin` não vem no `PATH`).
- `viaunix-auth` 1.0.1: ajusta `pam_succeed_if` em `/etc/pam.d/gdm-password` para ignorar `user_unknown` no 1º login de usuários da API (sem liberar `root`), adiciona `useradd --badname` para nomes com maiúsculas (ex.: `Brunog`) e registra no syslog qualquer saída antecipada/erro.
- Publicação: `scripts/repo-incluir.sh` publica só pacotes com versão nova (antes o reprepro recusava os `.deb` recompilados com mesma versão) e sempre exporta o índice.
- `viaunix-firewall` 1.0.1: usa `dpkg-divert` para `/etc/nftables.conf` (conflito com o pacote `nftables` ao instalar).
- `repo-server-setup.sh`: `Architectures` do reprepro sem `all` (erro "contains an architecture called 'all'"); pacotes `all` já são aceitos.
- Instalador: falha "Erro do Gerenciador de Pacotes" (apt remove, código 100) ao remover pacotes live. Adicionado `etc/calamares/modules/packages.conf` próprio, sem `live-task-*`.
- Build: conflito `grub-efi-amd64` x `grub-pc`; agora `grub-efi-amd64` + `grub-pc-bin` (instala em UEFI e BIOS), `shim-signed`, `efibootmgr`.
- Build: `auto/config` sem permissão de execução era ignorado pelo live-build (usava `testing`/`main`). Agora marcado como executável no Git e `build.sh` aplica `chmod +x`.
- Build: `--parent-archive-areas` com `non-free-firmware` (firmwares/microcode não eram encontrados); removidos `evince` e `network-manager-gnome` da lista (sem candidato no trixie; o `task-gnome-desktop` já traz leitor de PDF e integração de rede).

### Alterado
- Desktop definido como GNOME em vez de XFCE (ADR 0002); Calamares confirmado (ADR 0001).
- `docs/ambiente-de-build.md` com a URL real do repositório e instrução de `git pull`.
- Firewall, branding, `os-release`/`issue` saíram de `includes.chroot` para pacotes; a ISO instala só `viaunix-base` + itens do Live/instalador. `build.sh` agora gera os `.deb`.
- **Pré-requisito do build:** a chave pública do repositório precisa estar em `packages/viaunix-archive-keyring/usr/share/keyrings/` (ver docs).

### Adicionado
- VPN OpenVPN automática no login e desbloqueio (`viaunix-vpn` 1.0.0 + `viaunix-auth` 1.0.3 + `viaunix-base` 1.0.6, `docs/vpn.md`): conecta `openvpn-client@viaunix.service` usando o mesmo usuário/senha do login (salvos só em RAM `/run/viaunix-vpn/auth`), com `askpass` da chave privada e túnel mantido ativo mesmo com a estação bloqueada; `scripts/vpn-configurar.sh` embute o `.ovpn` no servidor sem versionar chaves privadas no GitHub. Ainda **não testado**.
- Assistente de rede no instalador (`docs/instalador-rede.md`): antes do Calamares pergunta se a conexão é cabeada ou Wi-Fi, lista os SSIDs, conecta via NetworkManager e só avança com comunicação com o servidor; a rede é copiada ao sistema instalado (`networkcfg`). Inclui `zenity`, `network-manager`, `wpasupplicant`, `rfkill` e `firmware-brcm80211` na ISO. Exige gerar ISO nova. Ainda **não testado**.
- Acesso remoto gráfico autônomo via MeshCentral (`docs/acesso-remoto.md`): `scripts/meshcentral-server-setup.sh` (porta `8090`), `scripts/meshcentral-configurar-agente.sh`, pacote `viaunix-remote` 1.0.0 (`WaylandEnable=false` no GDM + instalação automática do `meshagent`, incluído em `viaunix-base` 1.0.5) e botão **Tela Remota** no ViaUnix Manager. Ainda **não testado**.
- **ViaUnix Manager + `viaunix-agent`** (ADR 0007, `docs/manager.md`): painel web em `https://172.16.152.2:8443` (Nginx + FastAPI + PostgreSQL), cofre de senhas em **AES-256-GCM** com chave mestra externa e trilha de auditoria, login via API Júpiter (`ADMIN_USERS`) + admin local de emergência, migração automática de `maquinas.jsonl` e pacote `viaunix-agent` 1.0.0 (`viaunix-base` 1.0.4) para telemetria e ações remotas (reiniciar, desligar, atualizar APT, bloquear tela, rotacionar senhas e console remoto) sem abrir portas no firewall. Ainda **não testado**.
- Provisionamento automático no Calamares (`docs/provisionamento.md`): remove a tela de usuário/hostname/senha, gera credenciais aleatórias únicas (`viaunix-XXXXXX`, `adm-XXXXXX`, senhas fortes) e envia ao servidor `172.16.152.2:8088` (`scripts/provision-server-setup.sh`, `viaunix-maquinas`), com fila de reenvio offline (`viaunix-provision-retry.service`). Ainda **não testado**.
- Tela de login GDM (`viaunix-branding` 1.0.2): remove o logo do Debian 13, aplica o logo ViaUnix (`viaunix-gdm-logo.png` 96×96) + o mesmo papel de parede da área de trabalho no fundo do GDM (`viaunix-gdm-theme` via `gdm-theme.gresource`) e trava `disable-user-list=true` (campo de usuário sempre vazio para estação compartilhada). Ainda **não testado**.
- Google Chrome (`google-chrome-stable`) incluído automaticamente no repositório APT e na ISO via `scripts/baixar-chrome.sh` (`viaunix-base` 1.0.2).
- Atalho automático do Google Chrome na Área de Trabalho no GNOME (`viaunix-branding` 1.0.1): instala/habilita a extensão `gnome-shell-extension-desktop-icons-ng` (`ding@rastersoft.com`) e cria/confia o atalho em `Área de trabalho` via autostart XDG para usuários novos e existentes. Ainda **não testado**.
- Autenticação externa via API Júpiter (`viaunix-auth` 1.0.0, ADR 0006, `docs/autenticacao.md`): PAM (`pam-auth-update` + `pam_exec`), criação automática de usuário sem `sudo`, cache offline com `scrypt` e revogação, e login direto sem lista no GDM. Incluído em `viaunix-base` 1.0.1. Ainda **não testado**.
- `scripts/publicar-local.sh`: o servidor do repositório puxa do Git, gera os `.deb` e publica localmente (sem SSH/scp). Ainda **não testado**.
- Atualizações por APT (ADR 0005, `docs/atualizacoes.md`): pacotes `.deb` em `packages/` (`viaunix-base`, `-firewall`, `-branding`, `-release`, `-archive-keyring`), `repo.conf`, `scripts/build-packages.sh`, `scripts/publicar.sh`, `scripts/repo-server-setup.sh`. Ainda **não testado**.- Live exclusivo para instalação: abre só o Calamares em tela cheia, sem desktop/terminal (ADR 0004). Fuso America/Sao_Paulo no Calamares e `systemd-timesyncd`. Ainda **não testado**.
- Branding no boot (tema Plymouth `viaunix`), GRUB do sistema instalado (`/etc/default/grub.d/viaunix.cfg`) e Calamares (`/etc/calamares/branding/viaunix`, slideshow pt-BR). Ainda **não testado** em ISO.
- `gerar-wallpaper.ps1` agora também gera os derivados (GRUB, Plymouth, Calamares).
- Hooks com permissão de execução registrada no Git.
- Identidade visual Júpiter: papel de parede, tela de bloqueio e logo de login travados via dconf (ADR 0003).
- Script `scripts/gerar-wallpaper.ps1`.
- Guia de ambiente de build com VirtualBox (`docs/ambiente-de-build.md`).

### Adicionado (base inicial)
- Esqueleto do projeto com `live-build` sobre Debian 13 (trixie), amd64.
- Pacotes: GNOME, LibreOffice completo pt-BR, OpenVPN + NetworkManager, nftables, fail2ban, AppArmor, Calamares.
- Firewall nftables padrão (entrada negada, saída liberada).
- Identidade (`os-release`, `issue`) e locale pt-BR / fuso America/Sao_Paulo.
- Documentação em `docs/` e fluxo de versionamento.
