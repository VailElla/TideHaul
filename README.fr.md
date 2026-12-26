<p align="center">
  <a href="./README.md">English</a> &nbsp;·&nbsp; <a href="./README.zh-CN.md">简体中文</a> &nbsp;·&nbsp; <a href="./README.zh-TW.md">繁體中文</a> &nbsp;·&nbsp; <a href="./README.ja.md">日本語</a> &nbsp;·&nbsp; <a href="./README.ko.md">한국어</a><br>
  <a href="./README.es.md">Español</a> &nbsp;·&nbsp; <strong>Français</strong> &nbsp;·&nbsp; <a href="./README.de.md">Deutsch</a> &nbsp;·&nbsp; <a href="./README.ru.md">Русский</a> &nbsp;·&nbsp; <a href="./README.pt-BR.md">Português</a>
</p>

# TideHaul

Analysez les liens de partage à l’aide du navigateur, sélectionnez la résolution, gérez les files d’attente de téléchargement et consultez l’historique. La même interface web est partagée sur Windows, macOS et Linux. TideHaul est maintenu indépendamment par VailElla, avec les paramètres et les enregistrements de téléchargement stockés séparément de la distribution upstream.

## Télécharger et lancer

Téléchargez le package de la plateforme et son fichier correspondant `.sha256` depuis [GitHub Release](https://github.com/VailElla/TideHaul/releases/latest). Commencez par comparer le hash SHA-256, puis extraisez l’ensemble du dossier, en conservant `_internal`. Le package portable comprend Python, le noyau de parsing vidéo et l’moteur de stockage cloud Go—aucun outil de développement n’est requis.

| Plateforme | Suffixe de nom de fichier | Démarrage |
|---|---|---|
| Windows x64 | `windows-x64.zip` | Cliquez deux fois sur `TideHaul.exe` dans le répertoire d’extraction, ou exécutez `.\TideHaul.exe` |
| macOS Apple Silicon | `macos-arm64.tar.gz` | Extraisez à l’aide de `tar -xzf fichier`, naviguez dans `TideHaul`, et exécutez `./TideHaul` |
| Linux x64 (build Ubuntu 22.04) | `linux-x64.tar.gz` | Identique à ce qui précède ; nécessite glibc compatible ; Alpine/musl n’est pas applicable |

Sur Windows, exécutez `Get-FileHash fichier -Algorithm SHA256` ; sur macOS, utilisez `shasum -a 256 -c fichier.sha256` ; sur Linux, utilisez `sha256sum -c fichier.sha256`. Le paquet Windows n’est pas signé et le paquet macOS n’a ni signature Developer ID ni notarisation, de sorte que le système peut bloquer l’exécution. Si le paquet est compilé pour d’autres architectures ou ne peut pas être exécuté, lancez-le à partir du code source.

Après le démarrage, ouvrez [127.0.0.1:8787](http://127.0.0.1:8787/), gardez la fenêtre du terminal ouverte et appuyez sur Ctrl+C pour arrêter. La fusion audio et vidéo ainsi que le transcoding nécessitent d’installer **FFmpeg et FFprobe** séparément et de les ajouter à `PATH` ; certains sites exigent également Deno, et aucun de ces trois outils n’est inclus dans le package.

## Fuite depuis la source

Installez Python 3.13, [uv](https://docs.astral.sh/uv/) et FFmpeg (y compris FFprobe). Exécutez depuis le répertoire racine source.

```sh
uv venv --python 3.13
uv pip install -r web/requirements.txt
uv run --no-project --offline python -m web.server
```

Ouvrez [127.0.0.1:8787](http://127.0.0.1:8787/) sur le même ordinateur, collez le lien pour lequel vous avez l’autorisation de télécharger, et sélectionnez le format. Appuyez sur Ctrl+C pour arrêter le service. Le service continuera de fonctionner même après la fermeture du navigateur. Le moteur Go optionnel prend en charge le partage de stockage cloud et BT ; les téléchargements de vidéos et d’images fonctionnent sans lui. Pour plus de détails, consultez [Guides spécifiques à la plateforme et API](web/README.md).

Par défaut, il n’est utilisé que sur l’ordinateur local. À partir de la version 0.2.0, un proxy inverse restreint peut être configuré via [Guide de partage réseau local](web/README.md#可选局域网共享), permettant l’accès via des appareils mobiles ; dans la file d’attente ou dans l’historique, cliquez sur « Enregistrer sur cet appareil » pour récupérer les téléchargements et les pièces jointes terminés. Le service n’écoute toujours que sur les adresses loopback IPv4 et ne fournit pas d’authentification des comptes ; les utilisateurs partagés peuvent utiliser le même identifiant, les mêmes paramètres, les sauvegardes, la file d’attente, les liens originaux, les détails d’erreur et l’historique, et il ne doit pas être exposé à Internet public. L’historique des téléchargements, les adresses de partage et les journaux peuvent contenir des informations sensibles, donc ne les enregistrez pas. Lorsque Windows analyse certains liens YouTube, si aucun runtime JavaScript n’est disponible, le noyau peut télécharger et valider le runtime depuis la page de sortie officielle de Deno.

Les [Tableau de comparaison des fonctionnalités du navigateur](web/PARITY.md) et [Guide des comptes et des sauvegardes](web/ACCOUNTS.md) nouvellement ajoutés dans la branche de développement sont basés sur le code source et ne impliquent pas que ces fonctionnalités étaient déjà incluses dans le paquet de la version précédente.

## Développement

- [Vérifications de construction, de test et de sortie](RELEASING.md)
- L’interface web est intégrée à partir de [l’PR upstream de VailElla #12](https://github.com/MoyerZhang-Claude/link-downloader/pull/12) ; la version actuelle peut être interrogée à l’aide de `python -m web.server --version`.

## Source et licence

Sur la base de [MoyerZhang-Claude/link-downloader](https://github.com/MoyerZhang-Claude/link-downloader/tree/414e6e7ec1558bf1efbc98ebc94941184c6bc623), l’historique Git public est conservé. Copyright (C) 2026 MoyerZhang-Claude. Le projet original indiquait que le code avait principalement été écrit par Claude, et le noyau du cloud drive provient de [PanDL](https://github.com/MoyerZhang-Claude/cloud-drive-link-parsing). Merci à l’auteur original et à tous les contributeurs.

VailElla a supprimé l’intégration d’origine client, installateur et sortie le 2026-12-13, et maintient indépendamment la version Web. Le 2026-12-14, VailElla a porté sélectivement les corrections relatives aux téléchargements interrompus, aux écritures disques courtes, aux liens Quark et aux codes d’extraction, aux trackers torrent privés, et aux plages de commentaires à durée définie provenant de l’upstream [v2.8.1](https://github.com/MoyerZhang-Claude/link-downloader/tree/55027f1f05deae12796dea7dd0111db15f23f673), tout en conservant le numéro de version indépendant et le répertoire de données local. L’application mobile, le client de bureau d’origine et ses mises à jour automatiques n’ont pas été portés. Ce projet et ses modifications sont publiés sous [GNU GPL v3](LICENSE) sans aucune garantie. Les dépendances tierces suivent leurs licences respectives, notamment yt-dlp, anacrolix/torrent et FFmpeg. Veuillez ne traiter que du contenu autorisé au téléchargement.
