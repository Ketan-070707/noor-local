# NOOR V4 — Phase 2 (l'agent)

Version **4.0.0-alpha.19**. Noor n'est plus seulement un chat : il **agit**. Il cherche sur Internet, lit et range tes fichiers, crée de vrais documents Word, Excel, PowerPoint et PDF, exécute du Python et ouvre des applications. Presque tout se passe en arrière-plan ; il ne prend la souris et le clavier que si une tâche l’exige et que tu l’autorises.

## Nouveautés de la 4.0.0-alpha.19 (modèle local rapide)

Testé sur ce PC : les modèles qui « réfléchissent » (phi4-mini-reasoning, qwen3.5 en mode réflexion) mettaient
2 à 3 minutes par question sur le processeur. On garde donc **un seul modèle, sans réflexion, toujours prêt** :

- **`qwen3.5:4b` pour tout** (~3,4 Go), maths comprises : pour un exercice, Noor lui ajoute une consigne
  (étapes numérotées, vérification, résultat en gras), sans réflexion.
- **Toujours prêt** : chargé au démarrage de Noor et gardé en mémoire tant que Noor tourne, donc plus
  les ~8 s de chargement à chaque question. Il est libéré à la fermeture de Noor.
- **Consignes fixes mises en cache** par Ollama : l'heure et les souvenirs passent dans la question.
- **Le PC reste fluide** : 4 cœurs au maximum sur 8, réponse plafonnée, contexte de 4 096 jetons.
- **Gratuit d'abord** (activé) : le modèle local répond à tout ce qu'il peut. Seules les demandes
  d'action (fichiers, applications, documents) ou d'Internet passent à OpenAI. Hors ligne, Noor explique
  qu'il ne peut pas le faire.
- Réglages > Intelligence > Modèle local : une seule liste. `qwen3.5:2b` si c'est encore trop lent.
- Les anciens réglages (modèle maths, contexte 8 192) sont convertis automatiquement une fois.

## Nouveautés de la 4.0.0-alpha.17 (couper la parole à Noor)

- **Tu peux parler par-dessus Noor** pendant une conversation vocale : il se tait et t'écoute, **même avec les haut-parleurs**, sans s'interrompre en entendant sa propre voix.
  - Pendant que Noor parle, le micro n'est plus jamais envoyé à OpenAI. Avant, avec l'option active, Noor s'entendait dans les haut-parleurs et se coupait tout seul.
  - Un détecteur local (`noor/core/bargein.py`) compare le micro au volume de ce que Noor est en train de dire. Il apprend combien de sa voix revient dans le micro, et ne te donne la parole que si tu parles environ 2 fois plus fort que cet écho, pendant au moins 0,25 s. Une toux ou un claquement ne suffit pas.
  - Les 300 dernières ms de micro sont gardées : le début de ta phrase n'est pas perdu.
  - Option : Réglages > Voix > « Couper la parole en parlant ». Elle est active par défaut sur une nouvelle installation ; si tu l'avais coupée, rallume-la.
  - Limite : ce n'est pas une vraie annulation d'écho. Avec des haut-parleurs très forts, parle un peu plus fort que Noor ou baisse le volume. Avec un casque, une phrase normale suffit.
  - Ne concerne que la voix naturelle (temps réel), pas le mode classique.

## Nouveautés de la 4.0.0-alpha.16 (chaque message coûte moins cher)

- **Mise en cache** : chaque étape de l'agent renvoyait environ 5 500 tokens fixes (consignes et outils), facturés plein tarif.
  - Les consignes fixes passent en tête du message, sous forme de message « développeur ». OpenAI les relit depuis son cache, à environ 10 % du prix. Avant, elles passaient par le champ `instructions`, refacturé plein tarif à chaque appel.
  - L'heure et les souvenirs, qui changent à chaque message, passent juste avant ta question, pour ne plus casser le cache.
  - Même chose pour les réponses rapides (mode discussion).
  - Les réponses restent les mêmes : seul l'ordre des morceaux change.
- **Budget exact avec le cache** : les tokens relus depuis le cache sont comptés à leur vrai prix (3e colonne de `pricing.json`). Réglages > Dépenses affiche la part mise en cache.
- **Outils chargés à la demande** (expérimental, **coupé par défaut**, gpt-5.4 et suivants) : les paramètres de 20 outils rares (Word, PDF, optimisation, planification…) ne sont envoyés que si l'IA en a besoin. Gain d'environ 28 % des tokens d'outils. Si OpenAI refuse l'option, Noor revient seul au fonctionnement complet. À activer dans Réglages > Agent seulement si `Verifier_API_NOOR.bat` affiche « Outils à la demande acceptés ».
- **`Verifier_API_NOOR.bat`** fait 2 essais de plus : la mise en cache réelle (tokens relus au 2e appel) et l'acceptation des outils à la demande. Coût : moins d'un centime.
- **Base de données v5** : nouvelle colonne `cached_tokens` dans les dépenses. La migration est automatique au premier lancement.

## Nouveautés de la 4.0.0-alpha.15 (budget fiable, pannes vérifiées)

- **Le budget ne sous-estime plus jamais** :
  - les **recherches Web** sont comptées (0,01 $ par recherche, 0,025 $ pour l'ancienne version de l'outil) ;
  - la table de prix contient les modèles actuels (gpt-6.x, gpt-5.4-mini, gpt-5.4-nano…), avec les tarifs officiels OpenAI vérifiés le 9/12/2026 ;
  - un modèle **absent de la table** est compté **au tarif le plus cher**, au lieu de 0 € comme avant. Avant, avec gpt-5.4-mini, le budget mensuel ne se bloquait jamais. Réglages > Dépenses signale ces appels en orange.
- **`Verifier_API_NOOR.bat`** fait trois essais réels, sans couper ton Wi-Fi : ta vraie clé, une fausse clé, puis une coupure d'Internet simulée. Rapport dans `%APPDATA%\NOOR\verif_api.txt`. Coût : moins d'un dixième de centime, compté dans les dépenses.
- **Sans Internet, l'erreur arrive vite** : au maximum 10 s pour établir la connexion, au lieu d'une attente qui pouvait atteindre environ 3 minutes.
- **Plus d'échecs muets** :
  - « Oublier la clé » vérifie que la clé a vraiment disparu, et le dit sinon ;
  - si le collage automatique échoue (Ctrl+Alt+X), la réponse de Noor reste dans le presse-papiers au lieu d'être perdue ;
  - les autres échecs (copie, micros, captures d'écran, bilan du PC, rapport de diagnostic) laissent une trace dans le journal.
- **Tests** : `tests/test_reliability.py` passe à 21 tests : budget, clé invalide et coupure (avant et pendant la réponse), script de vérification, suppression de la clé.

## Nouveautés de la 4.0.0-alpha.14 (fiabilité + musique)

- **Plus aucune erreur perdue** : Noor tourne sans console, donc une erreur dans un clic, un minuteur ou un fil d'arrière-plan disparaissait sans trace. Elle est maintenant écrite dans `%APPDATA%\NOOR\logs\noor.log` (ligne `[crash]`). Un plantage complet de Qt laisse sa trace dans `logs\crash.log`.
- **Animation « nouveau titre » façon iPhone** (Réglages > Comportement) : à chaque nouveau morceau Spotify, la pilule s'ouvre avec la pochette, le titre, l'artiste et des barres qui dansent à la couleur de la pochette, puis se replie seule (3, 5 ou 8 s). Une animation courte signale aussi lecture/pause. Souris dessus : la pilule reste ouverte et montre les boutons précédent / lecture / suivant.
- **Musique plus fiable** :
  - une erreur passagère de Windows ne déclenche plus de fausse animation « nouveau titre » ;
  - une pochette arrivée en retard est relue (5 essais) au lieu d'être perdue jusqu'au redémarrage ;
  - la pochette n'est lue qu'une fois le titre stable, pour éviter d'afficher celle du morceau précédent ;
  - quand personne n'affiche la musique, Noor interroge Windows toutes les 2 s au lieu de 0,8 s.
- **Nouveaux tests** : `tests/test_reliability.py` (8 tests, avec une fausse session Spotify).

## Nouveautés de la 4.0.0-alpha.13 (« boost »)

- **Texte sélectionné → action** : sélectionne un texte n'importe où, puis Ctrl+Alt+X : Expliquer, Traduire, Corriger, Résumer, Reformuler ou une question libre. Copier, Remplacer (colle à la place de la sélection) ou Continuer dans Noor.
- **Musique dans la pilule** : titre Spotify en cours ; souris immobile dessus = boutons précédent / lecture / suivant (touches multimédia, marchent aussi avec les autres lecteurs).
- **Modes** : « mode révision » (ferme Discord, Steam, jeux…, coupe les notifications de Noor, Pomodoro dans la pilule), « mode jeu » (RAM libérée, mode performances), « mode normal » (tout revient).
- **Recherche dans mes fichiers par le sens** (à activer dans Réglages > Agent) : « retrouve mon CR sur la cuve rhéographique ».
- **Révisions** : nouvel onglet. Noor transforme un cours ou un TD en fiche + flashcards, puis te réinterroge avec la répétition espacée (Espace = réponse, 1/2/3 = raté/difficile/facile). Il corrige aussi un TD envoyé en photo.
- **Briefing du matin** (Réglages > Comportement) : météo, missions du jour, révisions à faire, lu à voix haute.
- **« Hey Noor »** (Réglages > Voix, désactivé par défaut) : détection 100 % locale, point orange sur la pilule quand le micro écoute.
- **Surveillance du PC** : alerte si la RAM, le processeur ou le disque s'emballent ; libération automatique de la RAM en option.
- **Mode hors ligne gratuit** (Réglages > Intelligence) : avec Ollama, un modèle local répond aux questions simples sans Internet.

- **On voit à travers la pilule** : quand la souris s'en approche, elle devient presque transparente, pour voir et cliquer ce qu'il y a derrière. Laisse la souris immobile dessus une seconde et elle réapparaît, cliquable.

- **La pilule ne bloque plus les clics** : passer dessus ou cliquer derrière (onglet, barre de titre...) fonctionne toujours. Elle ne devient cliquable que si tu laisses la souris immobile dessus environ une seconde (elle grossit légèrement pour le montrer). Ctrl+Alt+N l'ouvre aussi directement.

- **Noor prend beaucoup moins de RAM** : replié et inactif depuis 20 secondes, il libère ses bulles de chat, ses images et son lecteur audio, puis rend sa mémoire à Windows. Tout revient instantanément quand tu l'ouvres. Les longues discussions n'affichent que les 40 derniers messages (bouton pour voir les précédents). Réglages > Système : RAM utilisée par Noor, bouton « Alléger maintenant », interrupteur « Économie de mémoire ».

- **Contrôle de l'écran** : quand aucun autre outil ne suffit, Noor regarde l'écran et utilise la souris et le clavier pour faire la tâche dans une application (réglage Windows, logiciel, site où il faut cliquer...). Il demande l'autorisation une fois par mission. Ctrl+Alt+Q, ou bouger la souris toi-même, l'arrête aussitôt. Pendant le contrôle, la pilule reste petite et Noor n'apparaît pas sur ses propres captures. Jamais de mot de passe, de paiement ni d'envoi de message sans ta demande explicite. Modèle réglable dans Réglages > Agent (gpt-5.4-mini par défaut).

- **Conversation vocale naturelle** : Noor ne « lit » plus ses réponses. Il écoute et parle directement en audio (API Realtime d'OpenAI) : vraie voix, intonation, réponse quasi immédiate, comme le mode vocal de ChatGPT. Il agit aussi pendant la discussion (« libère ma RAM », « cherche la météo ») avec les mêmes outils et autorisations que l'écrit, puis te résume le résultat à l'oral. Tout reste écrit dans la discussion. Environ 2 centimes la minute avec le modèle mini (suivi dans Dépenses). Réglages > Voix : mode naturel ou classique, modèle, voix, et « couper la parole en parlant » si tu as un casque.

- **Noor optimise ton PC tout seul** : dis « optimise ma RAM » ou « mon PC rame » (à l'écrit ou à l'oral), ou clique sur « Optimiser maintenant » dans Mon PC. Noor fait un bilan, libère la RAM inutilisée, ferme proprement les applis gourmandes inutiles en arrière-plan, puis donne les chiffres réels avant/après. Il ne touche jamais à l'appli que tu utilises, ni aux processus système, ni à Python. Sur demande : nettoyage des fichiers temporaires, applis au démarrage, mode d'alimentation (performances / équilibré / économie). Les actions sans risque se font sans question ; la suppression des fichiers temporaires, la fermeture forcée et le démarrage demandent une confirmation.

- **Vraie conversation vocale** : Noor répond à l'oral et t'écoute de nouveau, comme au téléphone. Il parle dès la première phrase prête, et tu peux lui couper la parole.

- **Conversation vocale** : Ctrl+Alt+Espace (ou Ctrl+Alt+V / Ctrl+Alt+M si pris), ou le micro. Tu parles, Noor te répond à l'oral avec des phrases courtes, puis t'écoute de nouveau : une vraie discussion. Noor commence à parler dès la première phrase prête. Coupe-lui la parole avec le même raccourci ou un clic sur la pilule. Dis « au revoir » ou « c'est tout », ou tais-toi 9 secondes, pour terminer. Le micro n'est ouvert que pendant l'écoute. Tout reste écrit dans la discussion.
- **Lire les réponses tapées** : jamais ou toujours (Réglages > Voix). Neuf voix au choix et un réglage de volume. Sans Internet, Noor utilise la voix française de Windows. Le bouton Stop ou Ctrl+Alt+Q coupe tout (voix, écoute, conversation).
- **Regarde mon écran** : Ctrl+Alt+S, ou le menu de l'icône près de l'horloge. Noor fait une capture de l'écran où se trouve ta souris, la joint à un message et s'ouvre : tu poses ta question (exercice, message d'erreur, fenêtre CATIA…).
- **Titres automatiques** : après la première réponse, le modèle économique donne un titre court et parlant à la conversation, pour une fraction de centime.

## Nouveautés de la 4.0.0-alpha.4 (phase 3)

- **Onglet « Mon PC »** : processeur, mémoire, batterie, réseau et Wi-Fi, stockage, système, applications les plus gourmandes. Mesures réelles chaque seconde, avec mini-graphiques. Elles ne tournent que quand l'onglet est affiché, donc rien ne consomme en arrière-plan. Le bouton « Demander à Noor d'analyser » lui envoie les chiffres réels.
- **Fichiers et images dans le chat** : glisse-les sur Noor, clique sur « + » ou colle une capture avec Ctrl+V. Noor voit les images (exercice, schéma, message d'erreur) et lit les fichiers. Les images sont réduites à 1600 px pour aller vite et coûter peu.
- **Missions programmées** : « chaque lundi à 8 h, range mes téléchargements », « tous les soirs à 22 h, fais le point sur mes cours de la journée ». Noor les lance tout seul dans la conversation « Missions programmées » et te prévient. Celles manquées pendant que le PC était éteint sont rattrapées au démarrage. Tu peux les gérer dans Réglages > Planification (pause, lancer maintenant, supprimer).

## Nouveautés de la 4.0.0-alpha.3

- **La pilule laisse passer les clics** : repliée, elle ne bloque plus rien derrière elle (onglets, barres de titre). Garde la souris dessus environ 0,3 seconde : elle grossit légèrement et devient cliquable.
- **Mode rapide** : les questions simples reçoivent une réponse immédiate, sans charger les outils. Noor bascule tout seul en mode agent quand il doit agir (fichiers, Internet, documents). Réglable dans Réglages > Intelligence > Vitesse, avec le niveau de réflexion des modèles qui raisonnent.
- **Interface façon iPhone** : bulles iMessage, points « en train d'écrire », texte qui s'écrit en douceur, saisie en pilule, réglages en menu avec icônes colorées, interrupteurs iOS et pastilles de couleur.
- **La molette ne change plus les valeurs par accident** dans les réglages : elle fait défiler la page.
- **Rien ne bouge au survol** : les boutons Copier, Régénérer, etc. apparaissent en fondu sans décaler les messages.

## Ce que tu peux demander

- « Fais-moi une fiche de révision PDF sur la règle de la chaîne »
- « Range mon dossier Téléchargements par type de fichier »
- « Trouve mes fichiers du TD4 de Ma211 et résume-les dans un Word »
- « Télécharge ce PDF : https://… et fais-en un résumé de 2 pages »
- « Fais un tableau Excel de mon budget du mois avec les totaux »
- « Prépare une présentation de 8 diapositives sur les moteurs à réaction »
- « Qu'est-ce qui consomme le plus de RAM ? »
- « Ouvre Excel » / « Lance CATIA »
- « Souviens-toi que je préfère les fiches en PDF »

Pendant une mission, la pilule et la bulle de réponse affichent chaque étape réelle (✓ fait, ● en cours, ✕ erreur, ⊘ refusé). Les fichiers créés apparaissent sous la réponse : un clic ouvre le fichier ou son dossier. Par défaut, les résultats vont dans `Documents\Noor Workspace`.

## Autorisations

| Catégorie | Par défaut |
| --- | --- |
| Lire tes fichiers et les infos du PC | Toujours |
| Utiliser Internet | Toujours |
| Créer et modifier des fichiers | Demander (une fois par mission) |
| Exécuter du code Python | Demander |
| Ouvrir des fichiers et des applications | Demander |
| Enregistrer des souvenirs | Toujours |

- **« Demander »** : une carte apparaît dans le chat, avec trois choix : *Autoriser pour cette mission*, *Toujours autoriser* ou *Refuser*. Si Noor est replié, une notification te prévient. Tout est modifiable dans Réglages > Agent.
- **Toujours confirmés à part** : la mise à la corbeille, l'écrasement d'un fichier et l'exécution d'un programme. Noor ne supprime jamais définitivement un fichier.
- **Écriture limitée** aux dossiers autorisés : Documents, Téléchargements, Bureau, Images, OneDrive et le dossier des résultats.
- **Protection contre les consignes cachées** : un texte lu sur une page Web ou dans un fichier est marqué comme « donnée ». Noor ne suit pas les ordres qu'il contient.

## Installer

1. Double-clique sur **`Installer_NOOR.bat`**.
2. L'installateur vérifie Windows, trouve ton Python **sans le modifier**, crée un environnement isolé dans `%LOCALAPPDATA%\NOOR\venv`, installe les dépendances, lance les tests automatiques et le diagnostic, puis crée les raccourcis (Bureau et menu Démarrer) et démarre Noor.
3. Au premier lancement, clique sur la pilule, va dans **Réglages**, colle ta clé API OpenAI, puis clique sur **Enregistrer**. Noor teste la clé et liste les modèles réellement accessibles sur ton compte.

En cas d'échec, l'installateur affiche la raison. Le rapport complet est dans `install_log.txt`, et tes données ne sont pas touchées.

### Modèles locaux gratuits (Ollama, optionnel)

Noor peut répondre avec deux modèles installés sur le PC, sans rien payer :

| Rôle | Modèle conseillé | Taille | Quand |
|---|---|---|---|
| Généraliste | `qwen3.5:4b` | ~3,4 Go | Toutes les questions. Chargé au démarrage, sans réflexion, donc rapide. |
| Maths (facultatif) | `phi4-mini-reasoning` | ~3,2 Go | Seulement les exercices (équations, intégrales, limites…). Il réfléchit avant de répondre : plus juste, mais plus lent sans carte graphique. |

1. Installe Ollama depuis https://ollama.com/download (ou Réglages > Intelligence > Modèles locaux > « Installer Ollama »).
2. Clique sur « Télécharger les modèles » sans rien choisir : Noor télécharge les deux (~7 Go). En ligne de commande : `ollama pull qwen3.5:4b` puis `ollama pull phi4-mini-reasoning`.
3. Redémarre Noor. « Gratuit d'abord » est actif : les modèles locaux répondent à tout ce qu'ils peuvent, OpenAI ne sert que pour agir sur le PC ou chercher sur Internet.

Un seul modèle est en mémoire à la fois : après un exercice, Noor recharge le généraliste. Sur un PC lent, choisis « Aucun » pour le modèle maths (le généraliste fait alors les maths, sans réflexion) ou `qwen3.5:4b` (même modèle, réflexion activée, 0 Go en plus). `Diagnostic_NOOR.bat` vérifie qu'Ollama tourne et que les modèles sont présents.

## Utiliser

| Action | Comment |
| --- | --- |
| Ouvrir / replier Noor | Clic sur la pilule, clic sur l'avatar, ou **Ctrl+Alt+N** |
| Envoyer | **Entrée** (Maj+Entrée pour aller à la ligne) |
| Arrêter une réponse | Bouton ■, rond Stop dans la pilule, menu de l'icône près de l'horloge, ou **Ctrl+Alt+Q** |
| Conversation vocale (démarrer / couper la parole) | **Ctrl+Alt+Espace** (sinon Ctrl+Alt+V ou M) ou le micro |
| Regarde mon écran | **Ctrl+Alt+S** |
| Replier | **Échap**, ou clic ailleurs (réglable) |
| Avatar | Glisser pour le déplacer, **Ctrl+molette** pour le redimensionner, clic droit pour le menu |
| Conversations | Liste à gauche : recherche, clic droit pour renommer ou supprimer |
| Message | Copier, Modifier (la suite est régénérée), Régénérer, Réessayer après une erreur |

Tu peux écrire pendant que Noor répond : tes messages vont dans une file d'attente et sont traités dans l'ordre.

## Où sont mes données

- Conversations, réglages, images, journaux : `%APPDATA%\NOOR` (conservés aux mises à jour et réinstallations).
- Clé API : Gestionnaire d'identifiants Windows (jamais dans un fichier ni dans les journaux).
- Programme : ce dossier. Environnement Python : `%LOCALAPPDATA%\NOOR\venv`.

## Mettre à jour

Remplace le contenu de ce dossier par la nouvelle version, puis relance `Installer_NOOR.bat`. L'environnement, les données et la clé sont réutilisés.

## Désinstaller

`Desinstaller_NOOR.bat` propose deux modes : **garder mes données** (par défaut) ou **tout supprimer** (il faut taper `SUPPRIMER` pour confirmer).

## En cas de problème

Lance `Diagnostic_NOOR.bat`. Problème de connexion ou de clé : lance `Verifier_API_NOOR.bat`. Il vérifie Python, les modules, les images, la base, la clé, les réglages et les raccourcis, puis écrit `%APPDATA%\NOOR\diagnostic.txt` sans aucune donnée sensible. Le journal détaillé est dans `%APPDATA%\NOOR\logs\noor.log`.

## Rapport de tests (honnête)

| Test | Type | Statut |
| --- | --- | --- |
| Outils : fichiers, création et relecture de Word/Excel/PowerPoint/PDF, Python, arrêt, délai, extraction HTML, refus hors dossiers | UNIT, fichiers réels | **Exécuté et réussi** (Linux) + rendu PDF/PPTX vérifié visuellement |
| Boucle d'agent : mission complète, une autorisation par mission, refus, erreurs rattrapées, limite d'étapes, Stop, mémoire, marquage anti-injection, repli de la recherche | SIMULÉ (faux serveur OpenAI) | **Exécuté et réussi** (Linux) |
| Mission via le moteur + carte d'autorisation, Stop pendant l'attente d'autorisation | SIMULÉ + Qt | Écrit, **exécuté à l'installation** sur ton PC |
| Phase 1 : tests unitaires, simulés et d'interface | UNIT / SIMULÉ / INTÉGRATION | **Réussis sur ton PC** le 3/12 (installation) |
| Réglages : sauvegarde, valeurs par défaut, fichier corrompu | UNIT | **Exécuté et réussi** (Linux, Python 3.13) |
| Message sauvegardé avant l'API, survit à un arrêt brutal | UNIT | **Exécuté et réussi** (Linux) |
| Appel réel à l'API Responses d'OpenAI avec ta clé (outils, recherche Web) | WINDOWS RÉEL | **Non testé** : premier essai à faire par toi |
| Clé invalide, coupure avant / pendant la réponse, chat et agent | SIMULÉ (faux module OpenAI) | **Exécuté et réussi** (Linux) |
| Comptage des recherches Web, modèle sans tarif, budget qui se bloque | UNIT + SIMULÉ | **Exécuté et réussi** (Linux) |
| Contexte, recherche, renommage, suppression, modification | UNIT | **Exécuté et réussi** (Linux) |
| Calcul des coûts, budget, alertes 50/75/90/100 % | UNIT | **Exécuté et réussi** (Linux) |
| Routage des modèles, masquage des clés dans les journaux | UNIT | **Exécuté et réussi** (Linux) |
| Réponse en streaming, file d'attente, Stop < 500 ms, blocage du budget | SIMULÉ (faux fournisseur) | Écrit, **exécuté automatiquement à l'installation** sur ton PC |
| Construction de l'interface, pilule compacte et développée, avatar | INTÉGRATION | Écrit, **exécuté automatiquement à l'installation** sur ton PC |
| Clics à travers la pilule, raccourci depuis un jeu, multi-écrans, mise à l'échelle 125/150 % | WINDOWS RÉEL | **Non testé** : à vérifier sur ton PC |
| Appel API réel avec ta clé, clé invalide, coupure Internet | WINDOWS RÉEL | **À lancer** : `Verifier_API_NOOR.bat` |
| Démarrage avec Windows, notifications, désinstallation | WINDOWS RÉEL | **Non testé** |

## Limitations connues de cette version

- **Recherche Web intégrée** : chaque recherche est comptée dans le budget. Les jetons du contenu trouvé le sont aussi s'ils figurent dans le décompte renvoyé par OpenAI ; ce point n'est pas vérifié pour les petits modèles (bloc fixe de 8 000 jetons). Si ton modèle ne la prend pas en charge, Noor bascule automatiquement sur une recherche de secours gratuite.
- **PDF scannés** : leur texte n'est pas lisible (OCR prévu plus tard).
- Les **sites qui exigent une connexion** ou du JavaScript ne sont pas lisibles par `web_fetch` (navigateur isolé prévu plus tard).
- **Pas de formules LaTeX rendues** : le Markdown est affiché, mais les formules restent en texte.
- **Pas encore de glisser-déposer de fichiers** dans le chat : donne le chemin ou le nom du fichier, Noor le retrouve.
- **Tarifs** : `assets/pricing.json` (vérifié le 9/12/2026). Un modèle absent est compté au tarif le plus cher de la table, donc le budget surestime plutôt qu'il ne sous-estime. Les réductions pour « entrée en cache » ne sont pas appliquées, pour la même raison.
- Le Stop d'urgence est **Ctrl+Alt+Q** et non Ctrl+Alt+Pause, car beaucoup de portables n'ont pas de touche Pause.
- L'installateur crée l'environnement à partir de ton Python existant : un installateur `.exe` autonome (Inno Setup) est prévu en phase 6.

## Structure

```
NOOR_V4/
  Installer_NOOR.bat  Demarrer_NOOR.bat  Diagnostic_NOOR.bat  Verifier_API_NOOR.bat  Desinstaller_NOOR.bat
  noor_launcher.pyw     lanceur sans console
  assets/               logo, avatar, fond du chat, icone, table de prix
  installer/            install.ps1, uninstall.ps1
  noor/
    app.py              point d'entree, ordre d'initialisation strict
    doctor.py           diagnostic
    core/               store (SQLite), engine (file + Stop + autorisations), agent (missions), llm, costs, credentials
    tools/              files, documents, web, system  (un outil = une classe, ajout facile)
    system/             config, paths, log, winapi (raccourcis, plein ecran, demarrage)
    ui/                 island (Dynamic Island), chat, settings, avatar, theme
  tests/                test_core, test_tools, test_agent (+ faux serveur OpenAI), test_ui_smoke, test_reliability
```
