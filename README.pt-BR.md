<p align="center">
  <a href="./README.md">English</a> &nbsp;·&nbsp; <a href="./README.zh-CN.md">简体中文</a> &nbsp;·&nbsp; <a href="./README.zh-TW.md">繁體中文</a> &nbsp;·&nbsp; <a href="./README.ja.md">日本語</a> &nbsp;·&nbsp; <a href="./README.ko.md">한국어</a><br>
  <a href="./README.es.md">Español</a> &nbsp;·&nbsp; <a href="./README.fr.md">Français</a> &nbsp;·&nbsp; <a href="./README.de.md">Deutsch</a> &nbsp;·&nbsp; <a href="./README.ru.md">Русский</a> &nbsp;·&nbsp; <strong>Português</strong>
</p>

# TideHaul

Analise links de compartilhamento usando o navegador, selecione resolução, gerencie filas de download e visualize histórico. A mesma interface web é compartilhada entre Windows, macOS e Linux. TideHaul é mantido de forma independente pela VailElla, com configurações e registros de download armazenados separadamente da distribuição upstream.

## Baixar e Iniciar

Baixe o pacote da plataforma e seu arquivo correspondente `.sha256` em [GitHub Release](https://github.com/VailElla/TideHaul/releases/latest). Primeiro, compare o hash SHA-256, depois extraia toda a pasta, mantendo `_internal`. O pacote portátil inclui Python, o núcleo de análise de vídeo e o motor de armazenamento em nuvem Go—não são necessárias ferramentas de desenvolvimento.

| Plataforma | Sufixo do nome do arquivo | Como começar |
|---|---|---|
| Windows x64 | `windows-x64.zip` | Clique duplo em `TideHaul.exe` no diretório de extração, ou execute `.\TideHaul.exe` |
| macOS Apple Silicon | `macos-arm64.tar.gz` | Extraia usando `tar -xzf arquivo`, navegue até `TideHaul`, e execute `./TideHaul` |
| Linux x64 (build Ubuntu 22.04) | `linux-x64.tar.gz` | Igual ao acima; requer glibc compatível; Alpine/musl não é aplicável |

No Windows, execute `Get-FileHash arquivo -Algorithm SHA256`; no macOS, use `shasum -a 256 -c arquivo.sha256`; no Linux, use `sha256sum -c arquivo.sha256`. O pacote do Windows não tem assinatura e o pacote do macOS não possui nem assinatura de Developer ID nem notarização, então o sistema pode bloquear a execução. Se o pacote for compilado para outras arquiteturas ou não puder ser executado, inicie-o a partir do código-fonte.

Após o início, abra [127.0.0.1:8787](http://127.0.0.1:8787/), mantenha a janela do terminal aberta e pressione Ctrl+C para parar. A fusão de áudio e vídeo e a transcodificação exigem a instalação de **FFmpeg e FFprobe** separadamente e adicioná-los ao `PATH`; alguns sites também exigem Deno, e nenhuma dessas três ferramentas está incluída no pacote.

## Correr a partir da fonte

Instale o Python 3.13, [uv](https://docs.astral.sh/uv/) e FFmpeg (incluindo FFprobe). Execute a partir do diretório raiz da fonte.

```sh
uv venv --python 3.13
uv pip install -r web/requirements.txt
uv run --no-project --offline python -m web.server
```

Abra [127.0.0.1:8787](http://127.0.0.1:8787/) no mesmo computador, cole o link com o qual você tem permissão para baixar e selecione o formato. Pressione Ctrl+C para interromper o serviço. O serviço continuará rodando mesmo após o navegador fechar. O motor Go opcional suporta compartilhamento de armazenamento em nuvem e BT; downloads de vídeo e imagem funcionam sem ele. Consulte [Guias Específicos da Plataforma e API](web/README.md) para detalhes.

Por padrão, ele é usado apenas na máquina local. A partir da versão 0.2.0, um proxy reverso com acesso restrito pode ser configurado por meio de [Guia de compartilhamento na rede local](web/README.md#可选局域网共享), permitindo acesso por dispositivos móveis; na fila ou no histórico, clique em "Salvar neste dispositivo" para recuperar downloads e anexos concluídos. O serviço ainda só escuta em endereços loopback IPv4 e não fornece autenticação de conta; usuários compartilhados podem usar o mesmo login, configurações, backups, fila, links originais, detalhes de erro e histórico, e ele não deve ser exposto à internet pública. O histórico de downloads, endereços de partilha e logs podem conter informações sensíveis, portanto não os envie. Quando o Windows analisa certos links do YouTube, se não houver um runtime JavaScript disponível, o núcleo pode baixar e validar o runtime na página oficial de lançamento do Deno.

As novas adicionadas [Tabela de Comparação de Recursos do Navegador](web/PARITY.md) e [Guia de Conta e Backup](web/ACCOUNTS.md) no ramo de desenvolvimento são baseadas no código-fonte e não implicam que esses recursos já estivessem incluídos no pacote da versão anterior.

## Desenvolvimento

- [Verificações de Construção, Testes e Lançamento](RELEASING.md)
- A interface web está integrada a partir do [PR upstream de VailElla #12](https://github.com/MoyerZhang-Claude/link-downloader/pull/12); a versão atual pode ser consultada usando `python -m web.server --version`.

## Fonte e Licenciamento

Com base em [MoyerZhang-Claude/link-downloader](https://github.com/MoyerZhang-Claude/link-downloader/tree/414e6e7ec1558bf1efbc98ebc94941184c6bc623), a história pública do Git é preservada. Direitos autorais (C) 2026 MoyerZhang-Claude. O projeto original indicou que o código foi principalmente escrito por Claude, e o núcleo do drive na nuvem vem de [PanDL](https://github.com/MoyerZhang-Claude/cloud-drive-link-parsing). Obrigado ao autor original e a todos os colaboradores.

VailElla removeu a integração original do cliente, instalador e lançamento em 2026-12-13, e mantém de forma independente a versão Web. Em 2026-12-14, VailElla portou seletivamente correções para downloads interrompidos, escritas curtas no disco, links Quark e códigos de extração, rastreadores de torrent privados e intervalos de comentários com cronograma a partir do upstream [v2.8.1](https://github.com/MoyerZhang-Claude/link-downloader/tree/55027f1f05deae12796dea7dd0111db15f23f673), mantendo o número de versão independente e o diretório de dados local. O aplicativo móvel, o cliente desktop original e suas atualizações automáticas não foram portados. Este projeto e suas modificações são lançados sob [GNU GPL v3](LICENSE) sem quaisquer garantias. As dependências de terceiros seguem suas respectivas licenças, incluindo yt-dlp, anacrolix/torrent e FFmpeg. Por favor, trate apenas conteúdo autorizado para download.
