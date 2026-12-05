# Batocera to Ventoy

**Take your Batocera setup anywhere.** Turn your pre-configured Batocera USB drive (games, saves, settings, favourites, bezels and all) into a single bootable `.img` file for your Ventoy multiboot drive.

**You choose exactly what comes with you,** from a mini-selection of your favourite games to your whole collection. Include whole systems or just single games, add the games in your favourites and collections or the ones you have saves for, and fine-tune individual files if you like. Afterwards, sync saves between the image and your main Batocera drive, so your progress follows you either way.

This project started as a way to carry an on-the-go image of my favourite Batocera games on my multiboot drive. Your Ventoy stick already carries Linux installers, rescue tools and maybe a Windows ISO. Why not a retro games console too? Plug it into almost any PC, pick **Batocera** from the Ventoy menu, and you're playing with your own setup, exactly as you left it. When you're done, your saves are still there for next time.

> [!WARNING]
> **Your private settings come along too.** The image carries over all the settings and configuration from your Batocera drive exactly as they are. That includes Wi-Fi network names and passwords, logins for services such as RetroAchievements and ScreenScraper, network share, server and VPN settings, SSH keys and paired Bluetooth devices. If you lose the drive the image is on, or lend it out, this information may be accessible to whoever has it. If you don't want it in the image, start Batocera from your drive first and remove it (forget Wi-Fi networks, log out of services, unpair devices) before building. The tool also warns you about this before it reads your drive.

---

## What it does

- **Makes a portable copy of your Batocera drive** as one `.img` file, ready to boot from Ventoy.
- **Brings your setup along:** saves, settings, favourites, collections, scraped artwork and custom bezels all come with it.
- **Keeps your progress:** Batocera saves into the image itself, so your progress is kept between boots.
- **As small or as big as you like:** choose whole systems, or just your favourite games, games from your collections and games you have saves for.
- **Lets you fine-tune:** an explorer-style view shows every file and whether it goes in, and you can add your own files.
- **Edits images later:** add games, copy files out, back up your saves, sync saves between the image and your original drive, and grow or shrink the image.
- **Writes to USB and Ventoy drives efficiently:** build on your computer and copy the finished image to the drive in one go (or build directly on the drive), with real progress throughout. A failed copy never leaves half an image on the drive, and the finished image waits safely on your computer until it's copied or deleted.
- **Tells you exactly what happened:** a summary at the end shows whether everything went as expected, lists any file that couldn't be read or copied, shows everything that went in, and can be saved as a report.
- **Is safe by design:** building only reads your Batocera drive and never changes it. The only thing that writes to it is syncing saves, which shows you every change first and keeps a backup of anything it replaces. You review everything before anything is written, and you can cancel at any time.
- **Works your way:** a friendly browser interface, or a full terminal version.

It's a single Python file with no extra Python packages to install.

## How it relates to Ventoy

This project doesn't install or configure Ventoy. Here's a short summary of what Ventoy is and what it needs.

[Ventoy](https://www.ventoy.net) is a free, open-source tool that you install on a USB drive just once. After that, you simply **copy image files onto it**: ISO, IMG, WIM, VHD(x) or EFI files. At boot, Ventoy shows a menu of the images on the drive and starts the one you pick. There's no re-flashing every time you want something different.

A Ventoy drive has two partitions:

| Partition | What it's for |
|---|---|
| **Ventoy** (large, exFAT by default) | Where you copy your images. This tool saves the Batocera image here, or you copy it here yourself. |
| **VTOYEFI** (small) | Ventoy's own boot files. You don't touch this. |

Batocera is on Ventoy's list of tested images, and this tool produces an image in the same layout as an official Batocera image (a BATOCERA system partition and a SHARE data partition), just with your own data in it.

**What you need on the Ventoy side**

- A USB drive with Ventoy installed. See [Ventoy's install guide](https://www.ventoy.net/en/doc_start.html). Installing Ventoy erases the drive, so back it up first.
- Enough free space on the Ventoy partition for the image. The tool shows the size before building.
- A Ventoy partition that isn't FAT32. FAT32 can't hold files bigger than 4 GB, and images often are. Ventoy's default, exFAT, is fine.

**Good to know when booting from Ventoy**

- **Unplug your original Batocera drive first.** The image's partitions have the same names as the ones on that drive, so Batocera could start up using the wrong drive.
- **The first splash screen may look low-res** on some setups (for example when started from Ventoy, or on PCs that boot in legacy BIOS mode). It's only cosmetic: from the boot video onwards Batocera uses its own drivers, and nothing else is affected.

## Why Linux?

Batocera is itself based on Linux. Its data partition (SHARE) normally uses ext4, a Linux filesystem, and building the image needs standard Linux disk tools to copy partitions and create a new filesystem. So this tool runs on Linux, and the documentation is written for Linux. Any mainstream distribution should work.

## Requirements

- A Linux computer with **Python 3.6 or newer**.
- Standard disk tools: util-linux, e2fsprogs and rsync. The tool checks for them and offers to install anything missing (apt, dnf, yum, zypper, pacman, apk, xbps, eopkg and emerge are supported).
- Your Batocera USB drive.
- Administrator rights (sudo, doas or pkexec). The tool asks for your password before it reads your drive, so it can read every file (some are only readable by Batocera's own system account) and copy each one with its owner and permissions unchanged. It never sees or stores the password. For your security, access closes after 15 minutes without activity (never while something is running), and the tool tells you that's the only reason when it asks again.

## Quick start

1. Download `batocera_to_img.py`.
2. Plug in your Batocera drive (and your Ventoy drive, if you want to save straight onto it).
3. Run it, in either of these ways:

   - **From a terminal**, in the folder you downloaded it to. Nothing needs setting up first:

     ```
     python3 batocera_to_img.py
     ```

   - **By double-clicking it**, on desktops that run scripts this way (such as KDE Plasma on CachyOS). Make it executable once first: right-click it, choose **Properties**, then **Permissions**, and tick **Is executable** (the wording varies). Or run `chmod +x batocera_to_img.py`. Your file manager may ask whether to run the file or open it as text: choose **Run** or **Execute**.

   It opens in your web browser, and asks for your password in a normal system prompt when it needs it. For the text version, run `python3 batocera_to_img.py --terminal`. Once it's open, **Add to app menu** puts it in your applications menu, so next time it's one click away.

4. Follow the steps: choose your drive, pick systems and games, check the free space, and build.
5. Copy the `.img` onto your Ventoy drive (if you didn't save it there), unplug the original Batocera drive, and boot.

## Documentation

- **[User Guide](USER_GUIDE.md):** what it's for and how to use it, in a few minutes' reading.
- **[Technical Reference](TECHNICAL_REFERENCE.md):** how it works inside: every step, rule, function and safety measure.

## Status

**Version 0.1.** Developed and tested on CachyOS with Batocera 43.1, with Ventoy as the boot target. It should work on other distributions and Batocera versions, but they haven't all been tested. If something doesn't work for you, please open an issue and include your distribution and Batocera version.

## How this was made: an honest note about AI

This project was built entirely with AI, under my guidance. I designed what I wanted, tested every version on my own hardware, reported what went wrong and decided what to change. The code and documentation were written by an AI assistant (Claude, by Anthropic) through that back-and-forth.

I have basic coding knowledge and would call myself a "cowboy coder". I wouldn't have invested the time to build something this complete without AI, and I don't want to hide that. I'd rather you know how it was made and judge it on whether it works for you.

What that means for you:

- The code has been tested in real use, but not reviewed line by line by an experienced developer. Keep your original Batocera drive until you're happy with your image, and back up your saves (the tool can do that for you).
- Improvements, fixes and reviews from people who know more are very welcome.

## License

This project is licensed under the **GNU General Public License v3.0 or later** (GPL-3.0-or-later). See [LICENSE](LICENSE).

In plain words:

- **You're free to use, study, change and share it,** for any purpose.
- **If you share it, or a changed version of it, it must stay open source:** under the same licence, with the full source code available, so anyone else can change it freely too.
- This summary isn't legal advice; the [LICENSE](LICENSE) file is what counts.

## Not affiliated

This is an independent community project. It isn't affiliated with or endorsed by the Batocera or Ventoy projects. Batocera and Ventoy belong to their respective owners. Please don't ask them for support with this tool: open an issue here instead.

Many thanks to the [Batocera](https://batocera.org) and [Ventoy](https://www.ventoy.net) teams for their great work.
