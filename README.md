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
| 4 | Memória: área reservada contígua + memória virtual paginada, page faults, swap, LRU/FIFO/Segunda Chance, fragmentação e compactação | ✅ |
| 5 | Processos: ciclo de vida, threads, syscalls agendadas, mutex e deadlock, escalonador Prioridade + Round-Robin, métricas | ✅ |

## Executar no navegador

**https://gerorsch.github.io/bbc_so/**: o mesmo simulador, sem instalar nada.

O código Python roda dentro do navegador via [Pyodide](https://pyodide.org) (CPython compilado para WebAssembly), num terminal [xterm.js](https://xtermjs.org). Os comandos são os mesmos do terminal (`help` lista todos), e o menu **Roteiro** executa qualquer demonstração das cinco etapas. Tab completa comandos e caminhos, e ↑/↓ percorrem o histórico. A imagem da máquina (discos, usuários e arquivos) fica salva no IndexedDB do navegador, então sobrevive ao recarregar a página; **Nova máquina** começa do zero. Na primeira visita, o carregamento do Pyodide leva alguns segundos.

Para testar a versão web localmente:

```bash
python tools/build_web.py                # gera _site/ (página + simos.zip com o código e os roteiros)
python -m http.server -d _site 8000      # abra http://localhost:8000
```

A cada push na `main`, o workflow `.github/workflows/pages.yml` roda os testes, monta `_site/` e publica no GitHub Pages.

## Arquitetura

```
 shell (comandos) — sessão com as credenciais do usuário (MODO_USUARIO ou MODO_KERNEL)
   │
 Kernel ─────────────────────────────────────────────────────────── simos/kernel.py
   │  tabela de processos + relógio do sistema                      simos/proc/, simos/clock.py
   │
 Escalonador de CPU (Etapa 5) ──────────────────────────────────── simos/proc/scheduler.py
   │  threads NOVO → PRONTO → EXECUTANDO → BLOQUEADO → CONCLUÍDO
   │  filas de prioridade + Round-Robin; syscalls bloqueiam; mutex e deadlock
   │  cada instrução (1 ms) = 1 referência à memória virtual ↓
   │
 Gerência de memória (Etapa 4) ─────────────────────────────────── simos/mem/
   │  RAM física: área reservada (contígua) + área dinâmica (molduras)  simos/hw/ram.py
   │  page fault → página vem do executável (FS) ou do swap; páginas modificadas vão para o swap
   │  o swap é um arquivo do FS: a paginação vira E/S nos discos ↓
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

A **RAM é volátil**: processos e memória não vão para a imagem. Cada abertura da imagem (ou `reboot`) é um boot: o núcleo é carregado na área reservada e o swap listado em `/etc/fstab` é reativado, vazio.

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
python main.py demos/etapa4_reservada.txt       # Exemplo 4.1: área reservada, fragmentação externa e compactação
python main.py demos/etapa4_virtual.txt         # Exemplo 4.2: paginação, fragmentação interna, page fault, LRU e swap
python main.py demos/etapa4_integracao.txt      # executável no FS, swap cifrado no RAID 5, ACL, antivírus, reboot
python main.py demos/etapa5_processos.txt       # Exemplos 5.1–5.3: perfil de E/S, páginas na execução, syscall e mutex
python main.py demos/etapa5_escalonamento.txt   # Exemplo 5.4: Prioridade + RR, métricas, comparação, preempção, aging
python main.py demos/etapa5_concorrencia.txt    # threads e mutex, deadlock, syscalls com arquivos (ACL), SIGSEGV
```

A memória também é configurável numa máquina nova: `python main.py --new --reserved 4MB --kernel-size 1MB --virtual 128KB --page-size 4KB` (ou as mesmas opções em `format` e `reboot`).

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
| `create_process --name N --burst 8ms --priority 1 [--syscall "read_disk at 3ms (duration: 4ms)" \| "random"] [--threads N] [--critical "Mutex at 1ms for 2ms"] [--arrival 5ms] [--refs "2 7 4"]` | processo **escalonável** (Etapa 5): burst de CPU, prioridade (0 = mais alta), syscalls agendadas (várias separadas por `;`; `read_disk`/`write_disk` aceitam um arquivo), threads, região crítica, chegada e cadeia de páginas |
| `run_simulation [--steps N] [--process P]` | executa N ms da CPU mostrando cada instrução, a página referenciada, page faults, LRU e o resumo das molduras |
| `schedule [--algorithm Priority_RR\|priority\|priority_np\|rr\|fcfs\|sjf\|srtf] [--quantum 2ms] [--aging N] [--steps N]` | roda até o fim: filas iniciais, linha do tempo, Gantt e métricas (trocar a política 🔒) |
| `metrics`, `sched_status`, `mutex_status`, `proc_info --process P` | métricas, filas e estados, mutexes, histórico de estados de cada thread |
| `sched_compare [--quantum Q]` | a mesma carga simulada com todos os algoritmos (AWT, ATT, resposta, trocas) |
| `create_process --name N --size 10KB [--type normal\|critical] [--program /bin/x]` | cria processo: **crítico** 🔒 = contíguo na área reservada; **normal** = paginado (`--program`: código vindo de um executável) |
| `terminate_process --name N`, `ps` | encerrar (dono ou root) / listar processos e a memória de cada um |
| `memory_status [--reserved \| --virtual \| --swap]` | mapa da RAM, ocupação, fragmentação interna e externa, swap, EAT |
| `memory_compact --reserved` 🔒 | compactar a área reservada (realoca os blocos contíguos) |
| `translate_address --process P --page N [--offset O] \| --address A` | tradução página lógica → moldura física (ou base + deslocamento) |
| `execute_step --process P --instruction "LOAD_DATA Página 2"` | referência à memória: `LOAD_DATA`, `STORE_DATA <end> 'valor'`, `FETCH` |
| `access_pages --process P --pages "0 1 2 0 3" [--write]` | cadeia de referências num processo real (`0-7` = intervalo) |
| `page_table --process P` | tabela de páginas: moldura, bits V/R/M, proteção, origem, slot do swap |
| `page_simulate [--alg A \| --all] [--frames 3,4] r1 r2 ...` | simula FIFO, LRU, Segunda Chance e Ótimo numa cadeia de referências |
| `mem_policy [fifo\|lru\|clock]`, `mem_fit [first\|best\|worst]` | consulta/troca (🔒) a substituição de páginas e a estratégia contígua |
| `mem_report [--every N \| off]` | relatório de ocupação e fragmentação (periódico a cada N ms do relógio) |
| `swapon [--size 64KB] [--file F]` 🔒, `swapoff` 🔒 | criar/ativar e desativar o arquivo de swap |
| `reboot [--reserved R] [--virtual V] [--page-size P] [--kernel-size K]` 🔒 | reiniciar (a RAM é volátil; os discos ficam) |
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
| `format [--alloc E] [--block-size B] [--blocks N] [--raid R] [--disks N] [--disk-type hdd\|ssd] [--bpt N] [--wl on\|off] [--sched A] [--reserved R] [--virtual V] [--page-size P] [--kernel-size K] [--root-password P] [-y]` 🔒 | montar hardware novo, formatar e instalar o sistema base |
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

## Etapa 4 — Gerência de Memória

### Modelo híbrido

```
 0x000000 ┌───────────────────────────────┐
          │ Núcleo Base do SO (1 MB)       │  área RESERVADA (4 MB)
          │ processos críticos             │  alocação contígua, sem paginação
          │ (drivers do kernel...)         │  registros base/limite
 0x400000 ├───────────────────────────────┤
          │ moldura 0 | moldura 1 | ...    │  área DINÂMICA (128 KB = 32 molduras de 4 KB)
          │                                │  memória virtual paginada dos processos comuns
          └───────────────────────────────┘
                     ↕ page faults / swapping
          /swapfile no sistema de arquivos  (páginas modificadas expulsas da RAM)
          executáveis no sistema de arquivos (páginas de código)
```

`create_process --type critical` (só em MODO_KERNEL) carrega o processo **inteiro e contíguo** na área reservada. `create_process --type normal` gera só a **tabela de páginas**: nenhuma moldura é alocada até a página ser usada (**paginação por demanda**). Os tamanhos são configuráveis (`--reserved`, `--kernel-size`, `--virtual`, `--page-size`).

### Área reservada: alocação contígua, fragmentação externa e compactação

- Partições variáveis com escolha da lacuna por **first-fit**, **best-fit** ou **worst-fit** (`mem_fit`).
- Tradução por **registros base/limite**: físico = base + deslocamento; deslocamento ≥ limite é violação e encerra o processo.
- `memory_status --reserved` mostra o mapa do Exemplo 4.1 e o **diagnóstico de fragmentação externa**: memória livre, maior bloco contíguo, número de fragmentos, índice (1 − maior bloco / livre) e um pedido que falharia mesmo havendo espaço total.
- `memory_compact --reserved` **realoca** os blocos ocupados para o início da área: o conteúdo é copiado de fato na RAM (o SHA-256 de cada região é conferido antes e depois), só o registro base muda, e as lacunas se juntam num único bloco livre.

### Memória virtual: paginação, tradução e page faults

- Endereço lógico = (página, deslocamento); **físico = início da RAM dinâmica + moldura × tamanho da página + deslocamento** (`translate_address`).
- Cada entrada da tabela de páginas tem os bits **V** (presente), **R** (referenciada) e **M** (modificada), a **proteção** da página (código `r-x`, dados `rw-`) e o slot do swap.
- **Fragmentação interna**: a última página de cada segmento fica subutilizada (10 KB em páginas de 4 KB = 3 páginas, 2048 B desperdiçados). A criação do processo e o `memory_status --virtual` listam as páginas subutilizadas e o total.
- **Page fault** (`execute_step`, `access_pages`): a página ausente vem de onde está o seu conteúdo:
  - página de **código** → lida do **executável** no sistema de arquivos (`--program`);
  - página de dados nunca usada → moldura preenchida com zeros (**demand-zero**, sem E/S);
  - página expulsa antes → lida do **swap**.
- **RAM cheia**: o algoritmo de substituição escolhe a vítima e mostra o porquê. Vítima **modificada (M=1)** é gravada no swap; vítima **limpa** é descartada sem E/S, pois a cópia no swap ou no executável ainda vale. Sem swap, só páginas limpas podem sair; se todas forem modificadas, a alocação falha com "memória esgotada".
- **Proteção de memória**: acesso fora do espaço de endereçamento ou escrita em página `r-x` gera uma interrupção (trap) e o processo é encerrado (SIGSEGV), com registro no log de segurança. As molduras são zeradas antes de serem reaproveitadas por outro processo.

### Substituição de páginas

| Algoritmo | Critério |
|---|---|
| FIFO | expulsa a página que está há mais tempo na RAM |
| LRU | expulsa a página usada há mais tempo (pelo instante do último acesso no relógio do sistema) |
| Segunda Chance (relógio) | ponteiro circular sobre as molduras: R=1 ganha outra chance (R←0); a primeira com R=0 sai. O relógio zera os bits R a cada 20 ms, como numa interrupção periódica |
| Ótimo (OPT) | expulsa a que demorará mais a ser usada; só no simulador, por exigir conhecer o futuro |

A troca é global (a vítima pode ser de outro processo) e o algoritmo é escolhido com `mem_policy`. O `page_simulate` roda os mesmos algoritmos numa cadeia de referências. Na cadeia clássica do livro-texto com 3 molduras (`7 0 1 2 0 3 0 4 2 3 0 3 2 1 2 0 1 7 0 1`) dá **FIFO 15, LRU 12 e OPT 9 faltas**, e com `--frames 3,4` mostra a **anomalia de Belady** do FIFO (9 → 10 faltas com mais memória).

O relógio do sistema avança 1 ms por referência à memória. Ele é a base do LRU ("não é usada há 45 ms") e do relatório periódico (`mem_report --every N`). O `memory_status` também mostra a taxa de faltas e o **tempo efetivo de acesso**: EAT = (1 − p) × 100 ns + p × 8 ms no HDD (0,1 ms no SSD).

### Integração com as etapas anteriores

- **Etapa 1**: o swap é um arquivo (`/swapfile`, criado pelo `swapon`). Seus blocos são alocados pela estratégia do sistema de arquivos e o mapa slot → blocos é consultado a cada acesso, então até o `defrag` pode movê-los. O slot 0 guarda um cabeçalho com assinatura, como o do `mkswap`. A ativação fica registrada em `/etc/fstab` e é refeita no boot. Os executáveis também são arquivos, e suas páginas de código são lidas bloco a bloco.
- **Etapa 2**: cada page fault que lê do executável ou do swap, e cada página gravada no swap, vira requisição na fila de E/S. Ela é escalonada pelo braço do HDD (`io_trace`), espalhada pelo RAID (com auto-correção pelo espelho/paridade) ou gravada fora do lugar no SSD.
- **Etapa 3**:
  - processos críticos, compactação, swap e reboot exigem MODO_KERNEL;
  - cada processo tem dono, e só o dono ou o root pode inspecioná-lo ou encerrá-lo;
  - o carregador confere `r+x` no executável (ACL) e passa o arquivo pelo antivírus em tempo real;
  - o swap é `600 root:root`, e suas páginas são **cifradas com uma chave efêmera** (gerada no boot, mantida só na RAM) e autenticadas com HMAC. No disco só há texto cifrado, e após desligar o conteúdo é ilegível;
  - os blocos do swap entram no registro de integridade; o antivírus os confere sem procurar assinaturas no texto cifrado;
  - o swap ativo e o executável de um processo em execução não podem ser alterados nem apagados (texto ocupado).

## Etapa 5 — Processos, Escalonamento e Concorrência

### Criação com perfil de E/S e ciclo de vida

`create_process --burst` cria um processo **escalonável**:

```
create_process --name "App_Web" --burst 8ms --priority 1 --syscall "read_disk at 3ms (duration: 4ms)"
create_process --name "App_Render" --burst 5ms --priority 2 --syscall "random" --threads 2 --critical "Buffer_Video at 0ms for 3ms"
```

- **Memória (Etapa 4)**: processo normal → tabela de páginas (32 KB por padrão, alocação por demanda); `--type critical` (🔒) → região contígua na área reservada, prioridade 0 por padrão.
- **Threads** (modelo 1:1): cada thread é escalonada separadamente, executa o burst e compartilha o espaço de endereçamento do processo. O estado do processo é derivado do estado das threads.
- **Ciclo de vida**: `NOVO → PRONTO → EXECUTANDO → BLOQUEADO → PRONTO … → CONCLUÍDO`. Toda transição fica registrada com o instante e o motivo (`proc_info`). Com `--arrival` o processo fica NOVO até chegar. Processo encerrado à força fica `ENCERRADO`.
- **Syscalls**: `"<tipo> [arquivo] at Xms (duration: Yms)"`, com `X` em ms de CPU da thread. Os tipos são `read_disk`, `write_disk`, `net_recv`, `net_send`, `input` e `sleep`. `random` (ou `random(0.3)`) dispara E/S aleatória a cada instrução, com sorteio de semente fixa: a simulação é reproduzível.

### Execução: cada instrução referencia a memória virtual

Um passo do escalonador é **1 ms = 1 instrução = 1 referência à memória**. A página referenciada vem de `--refs` ou de um modelo de **localidade de referência** (75% das vezes perto da última página). O acesso passa pela gerência de memória da Etapa 4:

- tradução, HIT, page fault, substituição (LRU/FIFO/Segunda Chance), swap e bit M;
- código `r-x` é buscado com permissão de execução e dados são lidos/gravados;
- referência inválida gera SIGSEGV e o kernel encerra o processo.

`run_simulation` mostra cada passo (Exemplo 5.2):

```
--- STEP 3 (t=19ms) | Executando PID 101 (App_Web) ---
CPU lê: Página Lógica 04 -> [PAGE FAULT!]
Substituição LRU: Página Lógica 01 do PID 102 (não usada há 18ms) removida para o Swap.
Página Lógica 04 alocada na Moldura 00 (página nova: zerada). | Histórico LRU: Pág 04 atualizada (t=19ms)
```

Ao final, mostra o resumo das molduras usadas (moldura, processo/página, HIT ou PAGE FAULT, último acesso). Ao terminar, o processo devolve as molduras e o swap.

### Bloqueio automático: syscalls e mutex

- Ao atingir o instante agendado, a thread faz a syscall, passa a **BLOQUEADO** pelo tempo informado e libera a CPU. No fim da E/S, volta a PRONTO.
- **Syscalls com arquivo** (`read_disk /dados/x.csv at 1ms`): a leitura/gravação é real. Passa pelo monitor de referência com as **credenciais do dono** do processo (Etapa 3) e vira requisições nos discos (Etapa 2). Sem permissão, a syscall retorna **EACCES**, a thread não bloqueia, e a tentativa vai para o log de segurança.
- **Mutex** (`--critical "Nome at Xms for Yms"`; os nomes são globais, então processos diferentes podem disputar o mesmo mutex):
  - mutex ocupado → a thread vai para a fila de espera e fica **BLOQUEADA** (sem espera ocupada);
  - no unlock, o mutex passa direto para a primeira da fila (*hand-off*).
- **Deadlock**: a cada bloqueio por mutex o kernel percorre o **grafo de espera** (thread → mutex → dono → …). Se houver ciclo, ele é mostrado e quebrado encerrando o processo de menor prioridade, cujos mutexes são liberados.

### Escalonamento combinado: Prioridade + Round-Robin

- Uma fila por nível de prioridade (0 = mais alta). Sempre roda a fila de maior prioridade não vazia.
- Dentro do mesmo nível, **Round-Robin** com o quantum configurado: ao fim do quantum a thread volta para o fim da sua fila.
- **Preemptivo**: uma thread de prioridade maior que fica pronta (chegada ou fim de E/S) tira a atual da CPU.
- **Aging** opcional (`--aging N`): uma thread preterida por N ms sobe um nível, até sair da CPU, e assim não sofre inanição.
- Para comparação: `priority` (preemptivo, sem RR), `priority_np`, `rr`, `fcfs`, `sjf` e `srtf`. O `sched_compare` roda a mesma carga com todos eles.

No Exemplo 5.4, a linha do tempo do enunciado não é consistente: o App_Web executa 7 ms dos seus 8 de burst e a syscall não acontece aos 3 ms de CPU. O simulador produz a versão coerente da mesma carga (`demos/etapa5_escalonamento.txt`):

```
[0ms - 2ms]   Executando PID 101 | Quantum 2ms expirou -> Volta p/ Fila P1
[2ms - 4ms]   Executando PID 103 | Quantum 2ms expirou -> Volta p/ Fila P1
[4ms - 5ms]   Executando PID 101 | Dispara Syscall -> Estado BLOQUEADO (até t=9ms)
[5ms - 7ms]   Executando PID 103 | PID 103 CONCLUÍDO! (Fila P1 VAZIA)
[7ms - 9ms]   Executando PID 102 | Quantum 2ms expirou -> Volta p/ Fila P2
[9ms] Evento E/S: PID 101 encerra E/S de Disco -> Estado BLOQUEADO -> PRONTO
[9ms - 11ms]  Executando PID 101 | Quantum 2ms expirou -> Volta p/ Fila P1
...
[16ms - 17ms] Executando PID 102 | PID 102 CONCLUÍDO! (Fila P2 VAZIA)
```

### Métricas

Por thread:
- **Espera (WT)**: tempo na fila de pronto, igual a TAT − burst − tempo bloqueado;
- **Turnaround (TAT)**: conclusão − chegada;
- **Resposta**: 1º despacho − chegada;
- tempo **bloqueado** e page faults.

Do sistema:
- médias **AWT**, **ATT** e de resposta;
- **trocas de contexto**, separando as que trocam de processo (troca a tabela de páginas) das que só trocam de thread;
- **utilização da CPU** e vazão;
- preempções, quantum expirado, syscalls, esperas por mutex e deadlocks;
- **diagrama de Gantt**.

Espera e bloqueio são calculados pelos instantes do histórico de estados, então a conta fecha mesmo quando o relógio avança por outros comandos.

### Integração com as etapas anteriores

- **Etapa 1**: as syscalls `read_disk`/`write_disk` leem e gravam arquivos de verdade.
- **Etapa 2**: essa E/S entra na fila dos discos e é escalonada pelo braço, pelo RAID ou pelo SSD.
- **Etapa 3**:
  - processos críticos e a troca da política da CPU exigem MODO_KERNEL;
  - as syscalls usam a ACL com as credenciais do dono, e as negações vão para o log de segurança;
  - SIGSEGV, OOM e deadlock também são registrados no log.
- **Etapa 4**: cada instrução é uma referência à memória virtual, então a execução provoca page faults, atualiza o LRU e faz swapping. Processos críticos acessam a área reservada por base/limite. Ao terminar, o processo devolve as molduras e o swap.
- A política do escalonador (algoritmo, quantum, aging) é salva na imagem como a da memória; os processos, como a RAM, são voláteis.

---

## Estrutura do código

```
main.py                     ponto de entrada (argumentos, abre/cria a imagem)
webapp.py                   ponte para o navegador: saída ANSI para o xterm.js, perguntas sem bloquear
web/                        página da versão web (xterm.js + Pyodide)
tools/build_web.py          monta _site/ para o GitHub Pages
simos/shell.py              shell interativo (sessão, comandos, ajuda, roteiros)
simos/cli.py                parser de argumentos e leitura de senha
simos/kernel.py             monta hardware + volume + E/S + FS + segurança + memória + CPU; imagem da máquina
simos/clock.py              relógio do sistema (1 ms por referência à memória)
simos/proc/process.py       PCB e tabela de processos
simos/proc/thread.py        threads (TCB), syscalls agendadas, regiões críticas, histórico de estados
simos/proc/sync.py          mutex com fila de espera e detecção de ciclo (deadlock)
simos/proc/scheduler.py     escalonador: Prioridade + RR, preempção, aging, FCFS/SJF/SRTF/RR, métricas
simos/proc/commands.py      comandos do escalonador no shell
simos/proc/render.py        criação, passos, linha do tempo, Gantt, métricas e comparação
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
simos/hw/ram.py             RAM física simulada (vetor de bytes endereçável)
simos/mem/contiguous.py     área reservada: first/best/worst-fit, fragmentação externa, compactação
simos/mem/paging.py         tabela de páginas (bits V/R/M, proteção, origem do conteúdo)
simos/mem/replacement.py    FIFO, LRU, Segunda Chance e simulador (com Ótimo)
simos/mem/swap.py           arquivo de swap: slots, cabeçalho, páginas cifradas com chave efêmera
simos/mem/manager.py        gerência de memória: tradução, page faults, substituição, swapping, relatórios
simos/mem/commands.py       comandos de processos e memória do shell
simos/mem/render.py         mapas da RAM, tabelas de páginas, acessos e simulações
demos/                      roteiros de demonstração
tests/                      testes automatizados
```

## Testes

```bash
python -m unittest -v
```
