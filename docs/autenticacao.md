# Autenticação externa (`viaunix-auth`)

O pacote `viaunix-auth` integra o login do ViaUnix (GDM/GNOME, tela de bloqueio, SSH) à API da Júpiter:

- **Endpoint:** `POST https://api.jupiter.com.br/action/Usuario/logar`
- **Payload:** `{"usuario": "...", "senha": "..."}`
- **Aprovação:** HTTP 200 com `accessToken` não vazio.

## Como funciona no PAM
1. `pam_unix` roda primeiro (prioridade 256): coleta a senha e autentica **contas locais** (`root` e o administrador criado na instalação) sem depender da rede.
2. Se não for conta local, o PAM chama `/usr/sbin/viaunix-auth` via `pam_exec.so expose_authtok` (prioridade 192).
3. Se a API aprovar:
   - No primeiro login, cria o usuário Linux automaticamente (`/home/<usuario>`, shell `/bin/bash`, **sem `sudo`** e com senha local travada `!` em `/etc/shadow`).
   - Salva um hash `scrypt` com sal em `/var/lib/viaunix-auth/cache.json` (`0600 root:root`) para permitir login offline.
4. Se a API recusar (HTTP 4xx):
   - Apaga o cache offline daquele usuário (revogação imediata) e nega o login.
5. Se a máquina estiver **offline** (falha de comunicação com a API / sem rede):
   - Permite autenticar digitando **somente o código de 6 dígitos do Google Authenticator** diretamente no campo de senha (`TWOFA_OFFLINE_DIRECT=true`), pulando automaticamente o segundo prompt PAM na mesma tentativa.
   - Mantém também o cache `scrypt` local (`ALLOW_OFFLINE_CACHE=true`) para desbloqueio de tela (`Super+L`) offline.

## Autenticação em 2 Fatores (Google Authenticator — Obrigatória)
A partir do `viaunix-auth` 1.1.0, todo colaborador autenticado via API possui 2FA obrigatório via TOTP (Google Authenticator):

1. **Primeiro login (obrigatório):** ao abrir a sessão gráfica sem 2FA configurado, o assistente fullscreen `/usr/libexec/viaunix-2fa-setup` bloqueia o desktop exibindo o **QR Code** e a chave manual. O usuário precisa escanear no Google Authenticator e validar um código de 6 dígitos para liberar o acesso; cancelar ou fechar sem concluir encerra a sessão imediatamente.
2. **Isolamento de segurança:** os segredos ficam em `/var/lib/viaunix-auth/totp/<usuario>` (`0600 root:root`), gerenciados pelo daemon `viaunix-2fa.service` via socket Unix autenticado por `SO_PEERCRED` do kernel — o usuário comum não pode ler, alterar nem remover o próprio 2FA.
3. **Logins com API online (`TWOFA_MODE=offline_only`, padrão):** o colaborador entra normalmente apenas com **usuário e senha** (sem pedir o código 2FA toda vez).
4. **Falha na comunicação com a API (offline):** o 2FA entra automaticamente como contingência segura:
   - Se o usuário digitar **usuário + senha habitual**, o GDM solicita automaticamente o **Verification code** (6 dígitos do Google Authenticator).
   - Se o usuário digitar **somente o código de 6 dígitos diretamente no campo de senha**, entra direto sem pedir o código duas vezes.
5. **Contas administrativas locais (`root`, `adm-*`):** continuam autenticando apenas via `pam_unix`, sem 2FA, garantindo acesso de emergência para o suporte TI.
6. **Reset de 2FA (troca/perda de celular):** pelo menu `⋯` → **Resetar 2FA (Google Auth)** no ViaUnix Manager (auditado) ou via terminal:
   ```sh
   sudo /usr/sbin/viaunix-auth --reset-2fa nome_usuario
   sudo /usr/sbin/viaunix-auth --status-2fa
   ```

## Tela de login (GDM)
O pacote configura `disable-user-list=true` no GDM (`/etc/dconf/db/gdm.d/10-viaunix-auth`), exibindo direto os campos de **Usuário** e **Senha**, para qualquer colaborador digitar seu login sem precisar clicar em "Não está na lista?".

## Configuração
Arquivo: `/etc/viaunix/auth.conf` (permissão `600`, somente `root`).
- `API_URL` – URL de autenticação.
- `TIMEOUT` – tempo limite em segundos (padrão: `10`).
- `AUTO_CREATE_USER` – cria usuário local no 1º acesso (padrão: `true`).
- `USER_GROUPS` – grupos extras do usuário criado (`sudo` é sempre ignorado).
- `ALLOW_OFFLINE_CACHE` – permite desbloqueio/login sem rede usando hash da última senha válida (padrão: `true`).
- `VERIFY_TLS` – valida certificado HTTPS (padrão: `true`).
- `LOCAL_ONLY_USERS` – usuários que nunca consultam a API nem exigem 2FA (padrão: `root`; contas `adm-*` também são isentas).
- `REQUIRE_2FA` – ativa a exigência obrigatória de 2FA Google Authenticator (padrão: `true`).
- `TWOFA_ISSUER` – nome exibido no Google Authenticator (padrão: `ViaUnix`).
- `TWOFA_SKIP_UNLOCK` – dispensa o 2º fator ao desbloquear a tela `Super+L`, exigindo no login inicial (padrão: `true`).
- `TWOFA_OFFLINE_DIRECT` – permite autenticar offline digitando apenas o código de 6 dígitos no campo de senha quando a API estiver inacessível (padrão: `true`).

## Como testar e depurar
```sh
# Testar comunicação com a API (ou código 2FA offline) sem alterar usuários locais
sudo /usr/sbin/viaunix-auth --test nome_usuario

# Ver status do 2FA na estação / resetar 2FA de um usuário
sudo /usr/sbin/viaunix-auth --status-2fa
sudo /usr/sbin/viaunix-auth --reset-2fa nome_usuario

# Ver logs de autenticação e 2FA (nunca registra senha nem segredo)
journalctl -t viaunix-auth -t viaunix-2fa -n 30

# Conferir se os perfis PAM estão ativos em /etc/pam.d/common-auth
grep -E "viaunix|google_authenticator" /etc/pam.d/common-auth
```
