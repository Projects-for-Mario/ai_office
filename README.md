<div align="center">

<img src="office_icon.png" width="96" alt="">

# ИИ-офис

**Студия видео на твоём ПК: ИИ придумывает ролик, снимает, озвучивает, монтирует и публикует.**

<a href="https://github.com/Projects-for-Mario/ai_office/releases/latest/download/AIOffice-Setup.exe"><img src=".github/readme/download.svg" width="340" alt="Скачать ИИ-офис для Windows"></a>

[Что нового](https://github.com/Projects-for-Mario/ai_office/releases/latest) · [Українською](#українською) · [English](#english)

</div>

## Как установить

1. Нажми кнопку «Скачать ИИ-офис». Скачается один файл, `AIOffice-Setup.exe`. Больше ничего из репозитория качать не нужно.
2. Запусти его. Windows может показать синее окно «Система Windows защитила ваш компьютер», потому что у программы пока нет платной цифровой подписи. Нажми «Подробнее», затем «Выполнить в любом случае».
3. Дождись конца установки. Всё, чего не хватает на ПК, установщик скачает сам, поэтому нужен интернет.
4. Офис откроется в своём окне и по шагам проведёт до первого ролика.

Новые версии офис ставит сам, заново скачивать файл не придётся.

**Что понадобится:** Windows 10 или 11 и подключённый ИИ. Подойдёт Claude, ChatGPT, Gemini или другой из списка в офисе.

## Что умеет

- **Цеха под разные видео.** Мультики, нарезки стримов с Twitch и YouTube, ролики с голосом. Цех можно описать словами, офис соберёт его сам.
- **Весь путь ролика.** Идея, сценарий, картинка, голос, монтаж, обложка и описание.
- **Публикация по расписанию.** TikTok, YouTube и Instagram.
- **Обучение на примерах.** Покажи ролик, который нравится, и ИИ научится снимать похоже.
- **Управление с телефона.** Смотри, одобряй и запускай ролики, пока ПК работает дома.

## Українською

1. [Завантаж ШІ-офіс](https://github.com/Projects-for-Mario/ai_office/releases/latest/download/AIOffice-Setup.exe). Це один файл, більше нічого з репозиторію завантажувати не потрібно.
2. Запусти його. Якщо Windows покаже синє вікно із захистом, натисни «Докладніше», а потім «Усе одно запустити».
3. Дочекайся кінця встановлення, потрібен інтернет. Мову можна вибрати просто у вікні встановлювача.

Нові версії офіс встановлює сам. Потрібні Windows 10 або 11 і підключений ШІ: Claude, ChatGPT, Gemini чи інший.

## English

AI Office is a Windows app that runs a small video studio on your PC. AI agents write, draw, voice, edit and publish short videos to TikTok, YouTube and Instagram. The interface is in Russian and Ukrainian.

[Download the installer](https://github.com/Projects-for-Mario/ai_office/releases/latest/download/AIOffice-Setup.exe). It is a single file, so there is no need to clone the repository. It needs Windows 10 or 11 and a connected AI such as Claude, ChatGPT or Gemini.

<details>
<summary>Для разработчиков / For developers</summary>

- `office.py`, `studio_ws.py`, `launcher.pyw`: офис и его окно (Python 3.11). `*.html`, `*.js`: страницы.
- `installer.iss`, `build/`: установщик и сборка. Её запускает `.github/workflows/build.yml`.
- `license_server/`: сервер доступа и обновлений (Cloudflare Workers).

</details>
