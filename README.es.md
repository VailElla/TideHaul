<p align="center">
  <a href="./README.md">English</a> &nbsp;·&nbsp; <a href="./README.zh-CN.md">简体中文</a> &nbsp;·&nbsp; <a href="./README.zh-TW.md">繁體中文</a> &nbsp;·&nbsp; <a href="./README.ja.md">日本語</a> &nbsp;·&nbsp; <a href="./README.ko.md">한국어</a><br>
  <strong>Español</strong> &nbsp;·&nbsp; <a href="./README.fr.md">Français</a> &nbsp;·&nbsp; <a href="./README.de.md">Deutsch</a> &nbsp;·&nbsp; <a href="./README.ru.md">Русский</a> &nbsp;·&nbsp; <a href="./README.pt-BR.md">Português</a>
</p>

# TideHaul

Analiza enlaces compartidos utilizando el navegador, selecciona la resolución, gestiona las colas de descarga y consulta el historial. La misma interfaz web se comparte en Windows, macOS y Linux. TideHaul es mantenido de forma independiente por VailElla, con ajustes y registros de descarga almacenados por separado de la distribución upstream.

## Descargar y iniciar

Descargue el paquete de la plataforma y su archivo correspondiente `.sha256` desde [GitHub Release](https://github.com/VailElla/TideHaul/releases/latest). Primero, compare el hash SHA-256, luego extraiga toda la carpeta, manteniendo `_internal`. El paquete portátil incluye Python, el núcleo de análisis de vídeos y el motor de almacenamiento en la nube de Go—no se requieren herramientas de desarrollo.

| Plataforma | Sufijo del nombre del archivo | Cómo empezar |
|---|---|---|
| Windows x64 | `windows-x64.zip` | Haga doble clic en `TideHaul.exe` en el directorio de extracción, o ejecute `.\TideHaul.exe` |
| macOS Apple Silicon | `macos-arm64.tar.gz` | Extraiga utilizando `tar -xzf archivo`, navegue hasta `TideHaul`, y ejecute `./TideHaul` |
| Linux x64 (versión de Ubuntu 22.04) | `linux-x64.tar.gz` | Lo mismo que arriba; requiere glibc compatible; Alpine/musl no es aplicable |

En Windows, ejecute `Get-FileHash archivo -Algorithm SHA256`; en macOS, utilice `shasum -a 256 -c archivo.sha256`; en Linux, utilice `sha256sum -c archivo.sha256`. El paquete de Windows no tiene firma y el paquete de macOS no tiene ni firma de Developer ID ni notarización, por lo que el sistema puede bloquear la ejecución. Si el paquete está compilado para otras arquitecturas o no puede ejecutarse, inicíelo desde el código fuente.

Después del inicio, abra [127.0.0.1:8787](http://127.0.0.1:8787/), mantenga la ventana del terminal abierta y presione Ctrl+C para detenerlo. La fusión de audio y video y el transcodificación requieren instalar **FFmpeg y FFprobe** por separado y añadirlos a `PATH`; algunos sitios también requieren Deno, y ninguno de estos tres herramientas está incluido en el paquete.

## Ejecutar desde fuente

Instala Python 3.13, [uv](https://docs.astral.sh/uv/) y FFmpeg (incluido FFprobe). Ejecútalo desde el directorio raíz del origen.

```sh
uv venv --python 3.13
uv pip install -r web/requirements.txt
uv run --no-project --offline python -m web.server
```

Abre [127.0.0.1:8787](http://127.0.0.1:8787/) en el mismo ordenador, pega el enlace del que tengas permiso para descargar y selecciona el formato. Presiona Ctrl+C para detener el servicio. El servicio seguirá ejecutándose incluso después de que el navegador se cierre. El motor Go opcional admite el intercambio de almacenamiento en la nube y BT; las descargas de vídeo e imágenes funcionan sin él. Consulta [Guías específicas de la plataforma y API](web/README.md) para más detalles.

Por defecto, se utiliza solo en la máquina local. A partir de la versión 0.2.0, se puede configurar un proxy inverso restringido mediante [Guía de compartición de red local](web/README.md#可选局域网共享), lo que permite el acceso mediante dispositivos móviles; en la cola o en el historial, haga clic en "Guardar en este dispositivo" para recuperar descargas y adjuntos completados. El servicio todavía solo escucha en direcciones de bucle de IPv4 y no proporciona autenticación de cuenta; los usuarios compartidos pueden usar el mismo inicio de sesión, configuraciones, copias de seguridad, cola, enlaces originales, detalles de errores e historial, y no debe estar expuesto a Internet público. El historial de descargas, direcciones de compartición y registros pueden contener información sensible, así que no los subas. Cuando Windows analiza ciertos enlaces de YouTube, si no está disponible un runtime de JavaScript, el núcleo puede descargar y validar el runtime desde la página oficial de lanzamiento de Deno.

Las [Tabla de comparación de funciones del navegador](web/PARITY.md) y [Guía de cuenta y copia de seguridad](web/ACCOUNTS.md) recién añadidas en la rama de desarrollo se basan en el código fuente y no implican que estas funciones ya estuvieran incluidas en el paquete de la versión anterior.

## Desarrollo

- [Comprobaciones de construcción, pruebas y lanzamiento](RELEASING.md)
- La interfaz web está integrada desde [el PR upstream de VailElla #12](https://github.com/MoyerZhang-Claude/link-downloader/pull/12); la versión actual se puede consultar utilizando `python -m web.server --version`.

## Fuente y licenciamiento

Basado en [MoyerZhang-Claude/link-downloader](https://github.com/MoyerZhang-Claude/link-downloader/tree/414e6e7ec1558bf1efbc98ebc94941184c6bc623), se conserva el historial público de Git. Copyright (C) 2026 MoyerZhang-Claude. El proyecto original indicaba que el código fue escrito principalmente por Claude, y el núcleo del disco en la nube proviene de [PanDL](https://github.com/MoyerZhang-Claude/cloud-drive-link-parsing). Gracias al autor original y a todos los colaboradores.

VailElla eliminó la integración original del cliente, instalador y liberación el 2026-12-13, y mantiene de forma independiente la versión web. El 2026-12-14, VailElla portó selectivamente correcciones para descargas interrumpidas, escrituras cortas en disco, enlaces Quark y códigos de extracción, rastreadores de torrent privados y rangos de comentarios con temporización desde el upstream [v2.8.1](https://github.com/MoyerZhang-Claude/link-downloader/tree/55027f1f05deae12796dea7dd0111db15f23f673), manteniendo al mismo tiempo el número de versión independiente y el directorio de datos local. La aplicación móvil, el cliente de escritorio original y sus actualizaciones automáticas no fueron portados. Este proyecto y sus modificaciones se lanzan bajo [GNU GPL v3](LICENSE) sin garantías. Las dependencias de terceros siguen sus respectivas licencias, incluidas yt-dlp, anacrolix/torrent y FFmpeg. Por favor, maneje únicamente contenido autorizado para descargar.
