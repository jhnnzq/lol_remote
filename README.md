# LoL Remote

Controla o cliente do League of Legends pelo celular: escolhe modo, rota, procura partida, aceita, bane, escolhe campeão, feitiços e runas.

## Como rodar

1. Instale o Python 3 no PC (marque "Add to PATH").
2. Dê dois cliques em `iniciar.bat` (instala as dependências e liga o servidor).
3. Na primeira vez o Windows pergunta sobre o firewall: permita em **rede privada**.
4. Escaneie o QR code do terminal com o celular (mesmo Wi-Fi). Dá pra salvar na tela inicial pelo menu do navegador ("Adicionar à tela inicial") e usar como app.

O link tem um token; sem ele ninguém na rede consegue mexer. O token fica salvo em `lol_remote_config.json`, então o link continua o mesmo entre execuções.

## O que faz

| Tela no cliente | No celular |
|---|---|
| LoL fechado | Botão pra abrir o LoL |
| Início / Lobby | Escolher modo, rotas, ver jogadores, convidar amigos, responder convites e pedidos de amizade, passar a liderança, remover alguém, ver o elo, últimas partidas, procurar partida, sair |
| Na fila | Tempo, estimativa, cancelar, aviso de baixa prioridade |
| Partida encontrada | Aceitar / recusar (ou auto-aceitar, no topo) |
| Seleção de campeões | Times, bans, campeões separados por rota, busca, hover, travar/banir, feitiços, skins e chromas, página de runas, runas recomendadas pelo LoL, banco do ARAM |
| Em partida | Placar ao vivo, reconectar |
| Fim de jogo | Resultado, honrar, placar, jogar de novo |

## Editor de runas

Toque em **Editar** (na tela inicial ou na seleção). Escolha a árvore principal, a pedra angular, uma runa por linha, a árvore secundária (2 runas de linhas diferentes) e os 3 fragmentos. Tocar numa runa mostra o que ela faz. "⚡ Recomendadas" preenche o editor com as runas que o cliente sugere pro seu campeão e rota.

- Página sua editável → é sobrescrita.
- Página fixa do cliente ou "+ Nova página" → cria uma nova; se não houver espaço, reaproveita a página "LoL Remote".

## Trocas com aliados

Na seleção, toque num aliado pra pedir troca de **rota**, **campeão** ou **ordem de escolha**. Quando alguém pede uma troca pra você, aparece um aviso com Aceitar / Recusar e o celular vibra (se o navegador deixar).

## Chat

O botão **Chat** fica no topo. A aba **Grupo** aparece no lobby (com mais alguém no grupo), na seleção e depois do jogo. A aba **Amigos** funciona em qualquer tela: mostra seus amigos nos mesmos grupos do LoL, e tocar num deles abre a conversa. Pra mudar os grupos, organize no cliente do LoL. Mensagem lida no celular continua marcada como não lida no PC.

Na seleção as mensagens mostram a rota e o campeão, não o nome, porque o LoL pode esconder os nomes ali. Conta com chat restrito pela Riot só consegue ler.

## Placar e honra

O placar ao vivo usa a API oficial do jogo (porta 2999) e aparece quando a tela de carregamento termina. No fim, toque em quem quer honrar; quando os votos acabam, a votação fecha sozinha. Em **Últimas partidas**, toque numa partida pra ver o placar completo.

## Minha pool

Seus mains ficam na aba **★ Pool** da escolha de campeão. Pra montar a lista, toque em **Editar pool** (na tela inicial ou na própria aba) e depois nos campeões. Fica salva no PC em `lol_remote_pool.json`.

## Plano de bans e picks

Em **Editar plano**, na tela inicial, escolha até 6 campeões pra banir e 6 pra jogar em cada rota, na ordem de preferência. Na sua vez, o primeiro que estiver livre já vem marcado, mas nada é enviado pro LoL até você tocar em BANIR ou TRAVAR. Se você já declarou um campeão, ele vale mais que o plano. Fica salvo em `lol_remote_plan.json`.

## Avisos com o celular bloqueado

Em **Configurar avisos**, ligue a chave e siga os passos: instalar o app gratuito ntfy, assinar o canal e testar. O celular toca quando acha partida, na sua vez de banir ou escolher e quando chega mensagem. Com a página aberta na tela do celular, ele não toca.

Os avisos passam pela internet (ntfy.sh) só com textos fixos, sem nomes nem mensagens. O nome do canal é sorteado e fica em `lol_remote_config.json`; não divulgue, porque quem souber consegue ver os avisos.

## Elo

A tela inicial mostra liga, PDL, vitórias e derrotas da Solo/Duo e da Flex. O ganho ou a perda da última partida é calculado pelo app, comparando com o valor anterior guardado em `lol_remote_elo.json`, então só aparece depois da primeira ranqueada com o app ligado.

## Fila bloqueada

Se alguém do grupo levar punição (saiu da seleção, abandonou partida), a tela inicial mostra quem foi, o motivo e quanto falta. O botão de procurar volta sozinho quando o tempo acaba. O aviso aparece quando o LoL informa a punição, normalmente depois que alguém tenta procurar partida.

## Modo demo

Na tela inicial (ou com o LoL fechado), toque em **🧪 Modo demo**. Ele simula o cliente inteiro no navegador: nada é enviado pro LoL. **Telas** pula direto pra qualquer situação, **Pausar** congela o tempo e **Sair** volta pro app normal. O código fica em `web/demo.js` e os dados de campeões e runas em `web/demo.json`.

## Como funciona

O cliente do LoL roda um servidor local (LCU API) em `127.0.0.1` com porta e senha aleatórias. O `lol_remote.py` descobre esses dados pelo processo `LeagueClientUx.exe` (ou pelo `lockfile`), conversa com essa API e serve a página `web/index.html` na sua rede.

## Observações

- A LCU API não é oficialmente documentada pela Riot. Ferramentas como Blitz e Porofessor usam a mesma API, mas um patch pode mudar algum endpoint.
- **Runas recomendadas** criam uma página chamada "LoL Remote · Campeão". Se você não tiver espaço livre de página, apague uma ou renomeie uma pra começar com "LoL Remote" (o app só substitui páginas com esse nome).
- Porta padrão 5055. Pra trocar: `set LOLREMOTE_PORT=6000` antes de rodar.
- Se o botão "Abrir o LoL" não achar o Riot Client, ajuste `RIOT_CLIENT_PATHS` no topo do `lol_remote.py`.
