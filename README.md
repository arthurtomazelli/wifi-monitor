# Monitor Wi-Fi

Windows 10/11, Python 3.9+ e `psutil`. Um programa com dois modos: **notebook** e **hotspot**.

## Instalar

Copie a pasta para o computador e dê **dois cliques em `Instalar.cmd`**. A janela
pergunta se é um notebook ou o PC do hotspot e cria os atalhos. Se faltar o Python,
ela oferece instalar. É preciso internet (para o Python e o psutil).
Se o Windows mostrar um aviso por o arquivo ter sido baixado, use "Mais informações >
Executar assim mesmo".

Para remover: menu Iniciar > Monitor Wi-Fi > Desinstalar, ou "Aplicativos instalados".
Para atualizar: rode o `Instalar.cmd` novo (o `config.json` instalado é mantido).
O programa fica em `%LOCALAPPDATA%\Programs\MonitorWiFi`.

## Baixar em outro PC e atualizar

O repositório é privado, então é preciso entrar na sua conta do GitHub.

1. Instale o Git: `winget install -e --id Git.Git` (feche e reabra o PowerShell).
2. `git clone https://github.com/arthurtomazelli/monitor-wifi.git` (o navegador abre
   para o login na primeira vez).
3. Dois cliques em `Instalar.cmd`.

Para atualizar, dois cliques em `Atualizar.cmd`: ele baixa a versão nova e abre o
instalador. Marque de novo as opções do computador. O `config.json` instalado é mantido.

Sem Git: no GitHub, "Code > Download ZIP", extraia e abra o `Instalar.cmd`.

## Rodar à mão

```powershell
pip install -r requirements.txt
python app.py --modo notebook                      # só mostra
python app.py --modo notebook --dry-run            # mostra o que faria (comece aqui)
python app.py --modo notebook --auto               # troca de verdade
python app.py --modo notebook --dry-run --servidor 192.168.1.100:8765
python app.py --modo hotspot                       # no PC do hotspot (T testa, Q sai)
python app.py --atualizar-fabricantes              # baixa a lista de fabricantes (IEEE)
python -m unittest discover -s tests -t .
```

## Perfis de Wi-Fi no Windows

O programa só conecta usando perfis que o Windows já tem.

1. No PC do hotspot: Configurações > Rede e Internet > Hotspot móvel, com o mesmo nome
   e senha da rede principal.
2. No notebook, conecte na rede uma vez pela barra de tarefas.
3. Confira o nome do perfil com `netsh wlan show profiles`.

## Sem janela

No instalador, marque **Rodar escondido, sem janela**. Para encerrar: menu Iniciar >
Monitor Wi-Fi > **Parar o monitor**. No PC do hotspot, **Ver painel** abre a página
local. Erros vão para `logs/`.

## config.json

| Chave | Padrão | Significado |
|---|---|---|
| `device_name` | nome do PC | nome enviado ao servidor |
| `main` / `hotspot` | `Casa` | `ssid`, `profile` e `bssids` de cada rede |
| `ap_names` | `{}` | apelidos, ex.: `{"aa:bb:cc:00:00:01": "UniFi 2.4"}` |
| `limits.weak_dbm` / `very_weak_dbm` / `return_dbm` | -75 / -80 / -65 | limites em dBm |
| `limits.return_margin_db` | 8 | quanto a principal precisa superar o hotspot para voltar |
| `timings.weak_s` / `very_weak_s` / `return_s` / `cooldown_s` | 8 / 3 / 30 / 20 | tempos da troca |
| `timings.rescan_s` | 2 | intervalo entre consultas à lista de redes |
| `intervals.good_s` / `medium_s` / `weak_s` | 5 / 2 / 1 | leitura adaptativa |
| `intervals.battery_factor` | 2 | multiplica os intervalos na bateria |
| `intervals.scan_min_s` | 30 | mínimo entre buscas ativas (`WlanScan`) |
| `intervals.send_s` / `ping_s` / `hotspot_s` / `speed_s` | 5 / 5 / 5 / 2 | outros intervalos |
| `server.enabled` / `port` | `true` / 8765 | página e recebimento no PC do hotspot |
| `internet_host` | `1.1.1.1` | destino do ping |

**Dados do seu PC (BSSID etc.) não vão para o git.** Crie um `config.local.json` ao lado do
`config.json`; ele é lido por cima e está no `.gitignore`. Exemplo:
`{"hotspot": {"bssids": ["aa:bb:cc:00:00:01"]}}`.
| `speedtest.every_hours` | 0 (nunca) | teste periódico; gasta dados |

**Mesmo SSID nas duas redes:** `hotspot.bssids` é obrigatório. É assim que o notebook
sabe qual é o hotspot. O painel do modo hotspot mostra o "BSSID provável"; confirme
conectando o notebook ao hotspot e comparando com o BSSID na tela dele.

## Como a troca decide

- Na principal com sinal fraco pelo tempo configurado: vai ao hotspot, se ele estiver
  visível e melhor.
- No hotspot: só volta quando a principal está melhor que `return_dbm` por `return_s`
  **e** pelo menos `return_margin_db` acima do hotspot, mesmo que o hotspot esteja
  fraco.
- A conexão indica o BSSID. Se o driver não respeitar duas vezes, com SSIDs iguais a
  troca é suspensa (o perfil não escolhe o AP); com SSIDs diferentes, usa o perfil.
- Em bateria os intervalos dobram, então a troca pode demorar 1 a 2 s a mais.

Trocas ficam em `logs/notebook.log`; quedas do hotspot e da internet em
`logs/hotspot.log` (com rotação).

## --perf

```powershell
python app.py --modo notebook --perf                       # 3 fases de 60 s
python app.py --modo notebook --perf --perf-segundos 180
python app.py --modo hotspot --perf
```

Compara o programa (WlanAPI adaptativa), a WlanAPI a cada 1 s e o netsh a cada 1 s.
Salva em `logs/perf.txt`. Meça com o notebook conectado e, se quiser, na bateria.

## Página no PC do hotspot

`http://127.0.0.1:8765/`, **só neste PC**. Os outros aparelhos não conseguem ver nada.

Eles só podem **enviar** leituras, e precisam do código mostrado no fim do painel
(salvo em `chave.txt`; apague o arquivo para gerar outro). No notebook, digite o
código no instalador. Não há criptografia: use apenas em rede de confiança.

**Bateria do celular:** um atalho que faça `POST http://IP-DO-PC:8765/leituras` com o
cabeçalho `X-Chave` e o corpo JSON `{"name": "iPhone", "battery": 65}`. A bateria
aparece no aparelho que fez o envio (pelo IP e depois pelo MAC), então o `name` pode
se repetir. O valor vale por 24 h. No overlay, o id de linhas chamadas `iphone` ou
`ipad` inclui o MAC; deixe o endereço Wi-Fi privado em modo fixo para não mudar.
Para o raio de carregando, envie também `"plugged": true` ou `false` ao conectar e
desconectar o carregador; envios sem esse campo mantêm o último aviso.

## Limitações

- Os eventos de sinal dependem do driver; a leitura adaptativa funciona sem eles.
- A lista de redes é o cache do Windows. Busca ativa só com sinal fraco.
- O Windows não informa o canal do hotspot; ele aparece quando um notebook conectado
  ao hotspot envia leituras.
- Clientes do hotspot vêm da API de tethering. Se ela falhar, usa a tabela ARP, que pode
  listar quem já saiu. "Visto há" conta desde que o programa foi aberto.
- Windows 11: ligue a permissão de localização, ou a WlanAPI e o netsh negam acesso.
- Usar o rádio do PC para o hotspot tem limites; um access point no cabo é mais estável.
