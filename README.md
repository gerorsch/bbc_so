# SimOS — Protótipo de Sistema Operacional

| | |
|---|---|
| **Aluno** | George Queiroz |
| **Disciplina** | Sistemas Operacionais |
| **Professor** | Douglas Veras e Silva |
| **Curso** | Bacharelado em Ciência da Computação (BCC) — UFRPE |

Simulador de sistema operacional modular, desenvolvido em etapas. Cada etapa usa as anteriores: o sistema de arquivos grava em um volume, cada gravação vira requisição de E/S nos discos físicos, e assim por diante.

| Etapa | Conteúdo | Status |
|---|---|---|
| 1 | Sistema de arquivos: árvore, CRUD, alocação de blocos e fragmentação | ✅ |
| 2 | Entrada/Saída: fila e escalonamento do braço do disco, SSD (FTL e wear leveling) e RAID 0/1/4/5 | ✅ |
| 3 | Segurança: usuários e grupos, modo usuário × kernel, ACL rwx, criptografia em repouso, integridade e antivírus | ✅ |
| 4 | Gerenciamento de memória | — |
| 5 | Gerenciamento de processos | — |

## Arquitetura

```
 shell (comandos) — sessão com as credenciais do usuário (MODO_USUARIO ou MODO_KERNEL)
   │
 Kernel ─────────────────────────────────────────────────────────── simos/kernel.py
   │
 Monitor de referência (Etapa 3)      ACL rwx, sudo, auditoria      simos/security/
   │  todo acesso de usuário a arquivo passa por aqui
 Sistema de arquivos (Etapa 1)        árvore, i-nodes, alocação     simos/fs/
   │  registro de integridade: SHA-256 de cada bloco (Etapa 3)
   │  lê/grava "blocos lógicos" 0..N-1
 Volume (Etapa 2)                     disco único ou RAID 0/1/4/5   simos/io/volume.py
   │  traduz em operações nos discos físicos
 Fila de E/S + escalonador (Etapa 2)  FCFS, SSTF, SCAN, C-SCAN...   simos/io/
   │
 Discos físicos (hardware simulado)   HDD (trilhas, cabeça)         simos/hw/
                                      SSD (páginas, blocos, FTL)
```

A máquina inteira (configuração do hardware, estado de cada disco e conteúdo bruto) é salva em um arquivo de imagem (`simos.img`). O sistema de arquivos não é salvo à parte: ele vive dentro dos blocos dos discos e é **remontado** a cada execução (superbloco → bitmap → tabela de i-nodes → diretórios).

## Requisitos e execução

- Python 3.10+
- [rich](https://github.com/Textualize/rich) (saída colorida no terminal): `pip install -r requirements.txt`

```bash
# Shell interativo (cria simos.img: 1 HDD com 64 blocos de 4 KB, alocação indexada e o sistema base)
python main.py

# Máquina nova com outra configuração
python main.py --new --raid 5 --disks 3 --block-size 4KB --blocks 16 --alloc contiguous
python main.py --new --disk-type ssd --alloc indexed

# Roteiros de demonstração (usam demo.img para não tocar em simos.img)
python main.py demos/etapa1_indexada.txt        # Exemplos 1.1 e 1.2 do enunciado
python main.py demos/etapa1_contigua.txt        # fragmentação externa e compactação
python main.py demos/etapa1_fat.txt             # alocação encadeada (FAT)
python main.py demos/etapa1_crud.txt            # CRUD e caminhos absolutos/relativos
python main.py demos/etapa2_escalonamento.txt   # Exemplo 2.1 + comparação dos algoritmos + fila real do FS
python main.py demos/etapa2_raid5.txt           # Exemplo 2.2: RAID 5, falha simulada e reconstrução
python main.py demos/etapa2_raid_niveis.txt     # RAID 0, 1 e 4 comparados
python main.py demos/etapa2_ssd.txt             # SSD: coleta de lixo e wear leveling (com e sem)
python main.py demos/etapa3_acl.txt             # Exemplo 3.1: usuários, modos, ACL, sudo e auditoria
python main.py demos/etapa3_cripto_antivirus.txt  # Exemplo 3.2: criptografia, ataques ao disco e antivírus
```

O console começa como **root** (MODO_KERNEL), como um console de manutenção. A senha inicial do root é `root` (ou a informada em `--root-password` / `format --root-password`). Para trabalhar como usuário comum: `login --user <nome>`.

Dentro do shell, `help` lista os comandos e a tecla Tab completa comandos e caminhos. O comando `format` troca o hardware ou a estratégia a qualquer momento, por exemplo `format --raid 5 --disks 3 --alloc fat`.

## Comandos

🔒 = operação privilegiada: só em MODO_KERNEL (root, ou um membro do grupo `admin` via `sudo`).

| Comando | Descrição |
|---|---|
| `login [--user U] [--password P]`, `logout`, `whoami`, `id [U]`, `users`, `groups [U]` | sessão e identidade |
| `sudo [--password P] <comando>` | executa um comando em MODO_KERNEL (grupo `admin`) |
| `passwd [U] [--password NOVA] [--old ATUAL]` | troca de senha (de outro usuário, só o root) |
| `useradd <U> [--password P] [--group G] [--groups g1,g2]` 🔒, `userdel <U> [--remove-home]` 🔒 | contas (cria `/home/U`) |
| `groupadd <G>` 🔒, `groupdel <G>` 🔒, `usermod <U> --add-group G \| --remove-group G` 🔒 | grupos |
| `chmod <modo> <caminho>...` | permissões rwx (octal `750` ou simbólico `u+x,g-w`); só o dono ou o root |
| `chown <U>[:<G>] <caminho>...` 🔒 | dono e grupo |
| `access_matrix [dir]` | matriz de acesso: direitos efetivos de cada usuário sobre cada objeto |
| `encrypt_file <arq> --key K`, `decrypt_file <arq> --key K` | criptografia em repouso |
| `antivirus_scan [caminho] [--repair] [--quarantine] [--all]` 🔒 | integridade dos blocos e assinaturas maliciosas |
| `block_dump <bloco> \| --file <arq> [--part N] [--physical]` 🔒 | conteúdo bruto de um bloco (hex) |
| `block_tamper <bloco> \| --file <arq> [--part N] [--text T] [--physical]` 🔒 | ataque simulado: escreve direto no disco |
| `exec <arquivo>` | executa um roteiro guardado no sistema (exige r e x; antivírus em tempo real) |
| `audit_log [--tail N]` | log de auditoria `/var/log/seguranca.log` (root e grupo `admin`) |
| `sec_trace [on\|off]` | mostra cada verificação de ACL feita pelos comandos |
| `pwd`, `cd [caminho]`, `ls [-l] [caminho]`, `tree [caminho]` | navegação |
| `mkdir [-p] <dir>...` | criar diretório(s) |
| `create <arq> [--size 10KB \| --content "texto"] [-e] [--key K]` | criar arquivo (`-e` interpreta `\n`; `--key` já grava cifrado) |
| `cat [-a] <arq> [--key K]` / `read_file <arq> [--key K]` | ler o conteúdo |
| `stat <caminho>` | i-node e blocos (início/comprimento, cadeia FAT ou ponteiros do índice) |
| `write <arq> <texto> \| --size N` | sobrescrever (cresce ou encolhe) |
| `write_file <arq> <texto> \| --size N` | como `write`, mas cria o arquivo se não existir |
| `append <arq> <texto> \| --size N` | acrescentar ao final |
| `mv <origem> <destino>` | renomear ou mover |
| `rm [-r] <caminho>...`, `rmdir <dir>...` | remover |
| `fs_status [--details]` | mapa do disco e relatório de fragmentação |
| `defrag` 🔒 | compactar o disco |
| `io_trace [off\|resumo\|detalhado]` | mostrar a fila de E/S gerada por cada comando |
| `io_sched [fcfs\|sstf\|scan\|cscan\|look\|clook]` | escolher o escalonador do braço |
| `io_simulate [--alg A \| --all] [--head H] [--tracks N] [--dir up\|down] t1 t2 ...` | escalonar uma fila de trilhas informada |
| `disk_status` | discos físicos, cabeças, estatísticas e layout do RAID |
| `raid_map <arq>` | distribuição dos blocos de um arquivo entre os discos e a paridade |
| `raid_test <arq> [--disk N]` | teste de falha: derruba um disco e lê o arquivo por reconstrução |
| `raid_fail <N>`, `raid_replace <N>`, `raid_check`, `raid_test` 🔒 | falhar disco, substituir e reconstruir, verificar paridade |
| `ssd_status [N]` | páginas, coleta de lixo e desgaste do SSD |
| `format [--alloc E] [--block-size B] [--blocks N] [--raid R] [--disks N] [--disk-type hdd\|ssd] [--bpt N] [--wl on\|off] [--sched A] [--root-password P] [-y]` 🔒 | montar hardware novo, formatar e instalar o sistema base |
| `repeat <N> <comando>`, `source <roteiro>` | repetir um comando, executar um roteiro |

---

## Etapa 1 — Sistema de Arquivos

- **Árvore de diretórios** com caminhos absolutos (`/home/user/doc.txt`) e relativos (`doc.txt`, `../x`, `./y`).
- **CRUD** de arquivos e diretórios.
- **Blocos de tamanho fixo** (512 B, 1 KB, 4 KB, ... até 64 KB), com três estratégias de alocação escolhidas no `format`:
  - **Contígua**: cada arquivo ocupa um trecho de blocos consecutivos (first-fit). Ao crescer, estende no lugar ou é realocado.
  - **Encadeada (FAT)**: a tabela FAT guarda o próximo bloco de cada bloco.
  - **Indexada (i-node)**: cada arquivo tem um bloco de índice com os ponteiros para seus blocos de dados.
- **Diagnóstico** (`fs_status`): mapa visual colorido, lista bloco a bloco, fragmentação interna por arquivo, fragmentação externa, maior arquivo criável e indicação explícita da necessidade de compactação.
- **Compactação** (`defrag`): junta os blocos livres em um único trecho e elimina a fragmentação externa.

### Formato em disco

Tudo fica nos blocos do volume, como em sistemas de arquivos reais (ext2, FAT):

```
Bloco 0           superbloco: geometria, estratégia e posição de cada região (+ SHA-256 próprio)
Blocos seguintes  bitmap de blocos livres (1 bit por bloco)
                  tabela FAT (só na alocação encadeada; 4 bytes por bloco)
                  tabela de i-nodes (64 bytes: tipo, flags, permissões, dono, grupo, tamanho, datas, alocação)
                  tabela de integridade (SHA-256 de cada bloco: o "registro oficial" — Etapa 3)
Restante          área de dados: arquivos, diretórios e blocos de índice
```

Como no Unix, o i-node não guarda o nome. Um diretório é um arquivo especial cujo conteúdo são entradas de 32 bytes (nome de até 28 bytes + número do i-node). Em memória ficam só **caches** (i-nodes, árvore, bitmap/FAT, blocos de índice), por isso consultas como `ls` e `fs_status` não geram E/S.

Cada operação é uma **transação**: os blocos de dados são gravados durante a operação, os blocos de metadados alterados são gravados ao final, e se faltar espaço no meio do caminho o disco e os caches voltam ao estado anterior.

### Métricas

- **Fragmentação interna** = blocos alocados × tamanho do bloco − tamanho real (sobra no último bloco).
- **Fragmentação externa** (só na contígua) = blocos livres fora do maior trecho livre contíguo.
- **Necessidade de compactação** = SIM quando há fragmentação externa, isto é, quando o maior arquivo criável é menor que o espaço livre total. Na FAT e na indexada é sempre NÃO, porque qualquer bloco livre serve. Nelas o `defrag` é opcional e só reagrupa blocos dispersos.

---

## Etapa 2 — Entrada/Saída e Armazenamento

### Integração com o sistema de arquivos

O sistema de arquivos não acessa disco diretamente: ele lê e grava **blocos lógicos** em um **volume**. O volume traduz cada acesso em requisições nos **discos físicos**, e cada requisição entra na **fila de E/S** do disco correspondente, identificada pelo que está sendo lido ou gravado: dados de um arquivo, diretório, bloco de índice, bitmap, tabela de i-nodes, paridade...

As requisições de um comando são acumuladas e despachadas em lote ao fim dele, como o *plugging* do kernel Linux. No despacho:

1. **mesclagem**: pedidos idênticos ao mesmo bloco viram um só;
2. **escalonamento**: o algoritmo escolhido define a ordem de atendimento (HDD);
3. a cabeça se move e as estatísticas do disco são atualizadas.

Com `io_trace resumo` (padrão) cada comando mostra sua fila no formato do Exemplo 2.1; com `io_trace detalhado` aparece também a tabela de requisições.

### Escalonamento do braço (HDD)

O HDD tem trilhas (`--bpt` = blocos por trilha) e uma cabeça com posição e sentido. Algoritmos:

| Algoritmo | Ideia |
|---|---|
| FCFS | ordem de chegada |
| SSTF | sempre a requisição mais próxima da cabeça |
| SCAN (elevador) | varre até a extremidade do disco e inverte |
| C-SCAN | varre até a extremidade e volta ao início sem atender |
| LOOK / C-LOOK | como SCAN / C-SCAN, mas só até a última requisição |

Com a fila clássica do livro-texto (cabeça em 53; `io_simulate --all --head 53 98 183 37 122 14 124 65 67`) os totais conferem com a literatura: FCFS 640, SSTF 236, SCAN 236 (descendo), C-SCAN 382 (com o retorno), LOOK 299, C-LOOK 322. O Exemplo 2.1 dá 208 trilhas.

### SSD: acesso por páginas e desgaste das células

O SSD não tem braço (atendimento em ordem de chegada, tempo de acesso uniforme). O que ele precisa gerenciar é a flash:

- **Páginas e blocos**: grava-se por página, apaga-se por bloco (4 páginas). Uma página só pode ser gravada depois de apagada.
- **FTL** (Flash Translation Layer): não há sobrescrita no lugar. Regravar uma página lógica grava em outra página física e marca a antiga como inválida (mapeamento lógico → físico).
- **Coleta de lixo**: quando faltam blocos livres, escolhe o bloco com mais páginas inválidas, copia as válidas e o apaga.
- **Wear leveling**: o *dinâmico* grava sempre no bloco livre menos apagado. O *estático* move dados "frios" de blocos pouco apagados para que eles voltem a circular.
- **Over-provisioning** (páginas extras invisíveis ao sistema) e **TRIM** (o sistema de arquivos avisa quando libera um bloco).
- Métricas: **WAF** (escritas na flash ÷ escritas pedidas), apagamentos por bloco e desvio do desgaste.

Na demo `etapa2_ssd.txt`, o mesmo padrão de escritas (um arquivo regravado 80 vezes e o resto do disco parado) dá desgaste de 0 a 28 apagamentos por bloco **sem** wear leveling e de 5 a 8 **com** wear leveling (desvio padrão de 11,4 para 0,8).

### RAID

| Nível | Organização | Capacidade | Tolera |
|---|---|---|---|
| 0 | striping (blocos alternados entre os discos) | N discos | nenhuma falha |
| 1 | espelhamento (cada bloco em todos os discos; leituras alternadas) | 1 disco | N−1 falhas |
| 4 | striping + paridade XOR em disco dedicado | N−1 discos | 1 falha |
| 5 | striping + paridade XOR rotativa | N−1 discos | 1 falha |

- **Gravação com paridade** (read-modify-write): lê o dado antigo e a paridade antiga, grava o dado novo e a paridade nova (`P' = P ⊕ D ⊕ D'`). São 4 operações por escrita pequena, a "penalidade de escrita" do RAID 4/5, visível na fila de E/S.
- **Modo degradado**: com um disco falho, o bloco perdido é recalculado como o XOR dos demais blocos da faixa. Gravações em um disco falho ficam guardadas só na paridade.
- **Reconstrução** (`raid_replace`): o disco novo é preenchido faixa por faixa a partir dos sobreviventes.
- `raid_fail` apaga de fato o conteúdo do disco, então a leitura posterior só funciona porque a reconstrução por XOR é real.

---

## Etapa 3 — Segurança e Proteção

### Usuários, grupos e senhas

As contas ficam em arquivos do próprio sistema de arquivos simulado, no formato do Unix. Ler ou gravar esses arquivos gera E/S nos discos (Etapa 2), e eles são protegidos pelas permissões:

| Arquivo | Conteúdo | Permissões |
|---|---|---|
| `/etc/passwd` | `nome:x:uid:gid:descrição:home` | 644 root:root |
| `/etc/group` | `nome:x:gid:membros` | 644 root:root |
| `/etc/shadow` | `nome:$pbkdf2-sha256$iterações$salt$hash` | **600** root:root |

As senhas nunca são guardadas: só o **hash PBKDF2-HMAC-SHA256** com **salt aleatório de 16 bytes** e 100.000 iterações. A conferência é feita em tempo constante (`hmac.compare_digest`). A formatação instala o sistema base: `root`, os grupos `admin` (pode usar sudo) e `users`, os diretórios `/home`, `/root` e `/var/log`, a base de assinaturas e o log de auditoria.

### Modo usuário × modo kernel

- A sessão tem credenciais (uid, gid, grupos). O root (uid 0) trabalha em **MODO_KERNEL**; os demais em **MODO_USUARIO**. O prompt mostra isso: `root@simos:/#` e `carlos@simos:/home/carlos$`.
- **Operações críticas** (🔒 na tabela de comandos: formatar, mexer no RAID, contas, `chown`, antivírus, acesso direto aos blocos...) são recusadas em modo usuário e registradas no log.
- `sudo` eleva um comando para MODO_KERNEL se o usuário for do grupo `admin` e confirmar a **própria** senha; ao terminar, a sessão volta ao modo usuário.

### Controle de acesso (ACL rwx)

Cada i-node guarda dono, grupo e 9 bits de permissão (`rwxr-x---` = 750). Todo acesso de usuário a arquivo passa pelo **monitor de referência** (`simos/security/monitor.py`), com as regras POSIX:

- vale a classe do **dono** se o usuário for o dono; senão a do **grupo** se ele pertencer ao grupo do objeto; senão a de **outros**;
- atravessar um caminho exige `x` em cada diretório; ler exige `r`; alterar exige `w`; executar exige `r` e `x`;
- criar, apagar ou renomear exige `w` e `x` no diretório pai; `chmod` só pelo dono ou root; `chown` só pelo root;
- o root ignora `r`/`w`, mas precisa de algum bit `x` para executar um arquivo.

Uma negação mostra o painel do Exemplo 3.1 (objeto, dono, permissões, ação pedida e a classe que decidiu) e é registrada em `/var/log/seguranca.log`. `access_matrix` mostra a **matriz de acesso** (usuários × objetos, com os direitos efetivos), e `sec_trace on` mostra cada verificação feita.

### Criptografia em repouso

`encrypt_file` cifra o conteúdo **antes** de ele ser gravado nos blocos: os blocos físicos só contêm texto cifrado (confira com `block_dump`).

- **Chave**: derivada da senha informada com PBKDF2-SHA256 e salt próprio de cada arquivo.
- **Cifra**: fluxo SHA-256 em modo contador (keystream = SHA-256(chave ‖ nonce ‖ contador)).
- **Autenticação**: HMAC-SHA256 sobre cabeçalho e texto cifrado (*encrypt-then-MAC*), que detecta chave errada ou adulteração.
- O arquivo fica marcado como cifrado no i-node. Ler sem `--key` mostra só o texto cifrado; `write`/`append` com `--key` regravam cifrado; `decrypt_file` volta ao texto claro.

Só a biblioteca padrão do Python é usada (não há AES nela); a construção acima é a de uma PRF em modo contador com MAC.

### Integridade e antivírus

- **Registro oficial**: toda gravação feita pelo sistema de arquivos atualiza o SHA-256 do bloco na tabela de integridade, uma região de metadados no disco. Superbloco e tabela de integridade têm checksum próprio.
- **Verificação em toda leitura**: se o hash não confere, o bloco foi alterado por fora do sistema de arquivos. Com RAID 1/4/5 o kernel busca a cópia íntegra (espelho ou reconstrução pela paridade), confere o hash e regrava (**auto-correção**, como no ZFS). Sem redundância, a leitura é bloqueada.
- **`antivirus_scan`**: confere superbloco, tabela de integridade, metadados e todos os blocos em uso, e procura **assinaturas maliciosas** no conteúdo (base em `/etc/assinaturas.db`, com os padrões codificados em hex para a base não se detectar a si mesma). `--repair` corrige pela redundância; `--quarantine` move os infectados para `/quarentena` com permissões 000. Arquivos cifrados têm a integridade conferida, mas o conteúdo não é inspecionado (`[OK - Criptografado e Íntegro]`).
- **Antivírus em tempo real**: `exec` verifica as assinaturas antes de executar um roteiro.
- **`block_tamper`** simula o ataque: grava direto no disco sem passar pelo sistema de arquivos. Com `--physical` altera só um disco físico (a redundância do RAID ainda tem a cópia boa); sem ela, grava pelo volume (o RAID também é atualizado e não sobra cópia boa).

---

## Estrutura do código

```
main.py                     ponto de entrada (argumentos, abre/cria a imagem)
simos/shell.py              shell interativo (sessão, comandos, ajuda, roteiros)
simos/cli.py                parser de argumentos e leitura de senha
simos/kernel.py             monta hardware + volume + E/S + sistema de arquivos + segurança; imagem da máquina
simos/fs/layout.py          formato em disco: superbloco, i-nodes, bitmap, FAT, região de integridade
simos/fs/integrity.py       registro oficial (SHA-256 por bloco), verificação na leitura e auto-correção
simos/fs/filesystem.py      árvore, caminhos, CRUD, transações, montagem e compactação
simos/fs/allocation.py      estratégias: contígua, FAT e indexada
simos/fs/diagnostics.py     mapa de blocos e fragmentação
simos/fs/render.py          exibição do sistema de arquivos
simos/hw/hdd.py             HDD: trilhas e cabeça
simos/hw/ssd.py             SSD: FTL, coleta de lixo, wear leveling, TRIM
simos/io/volume.py          volume único e RAID 0/1/4/5 (paridade, degradado, reconstrução)
simos/io/scheduler.py       FCFS, SSTF, SCAN, C-SCAN, LOOK, C-LOOK
simos/io/manager.py         despacho da fila: mesclagem, escalonamento, estatísticas
simos/io/render.py          exibição da E/S, do RAID e do SSD
simos/security/accounts.py  usuários e grupos em /etc/passwd, /etc/group, /etc/shadow
simos/security/crypto.py    hash de senhas (PBKDF2) e criptografia de arquivos (SHA-256-CTR + HMAC)
simos/security/acl.py       credenciais, modos, regra rwx dono/grupo/outros
simos/security/monitor.py   monitor de referência: todo acesso de usuário passa por ele
simos/security/audit.py     log de auditoria com rotação
simos/security/antivirus.py integridade dos blocos, assinaturas e quarentena
simos/security/install.py   instalação do sistema base na formatação
simos/security/commands.py  comandos de segurança do shell
simos/security/render.py    painel de ACL, relatório do antivírus, matriz de acesso, dump
demos/                      roteiros de demonstração
tests/                      testes automatizados
```

## Testes

```bash
python -m unittest -v
```
