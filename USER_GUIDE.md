# Batocera to Ventoy Image Builder: User Guide

Version 0.1

## What it's for

[Ventoy](https://www.ventoy.net) lets one USB drive boot many systems: you copy image files onto it and pick one from a menu. This tool puts **Batocera** on that drive.

It turns your Batocera USB drive into one `.img` file. Copy the file onto your Ventoy drive (or save it there directly) and Batocera appears in Ventoy's menu next to everything else.

- **Your saves, settings and favourites come with you,** and new saves are kept inside the image between boots.
- **You choose what goes in:** whole systems, or just the games you play, so the image fits your drive.
- **Building only reads your Batocera drive,** and never changes it. The only thing that writes to it is syncing saves, which shows every change first and backs up anything it replaces.

You can also **edit an image later:** add games, take files out, back up your saves, sync saves with your Batocera drive, or make the image bigger or smaller.

## What you need

- A Linux computer with Python 3.6 or newer (almost every distribution has it).
- Your Batocera USB drive.
- Enough free space for the image, on a drive that isn't FAT32 (your Ventoy drive's data partition is usually exFAT or NTFS, which is fine).

The tool checks for the standard disk tools it needs and offers to install any that are missing.

It asks for your password before it reads your drive. Some of Batocera's files can only be read by its own system account, and reading as administrator means every file is copied with its owner and permissions unchanged, so Batocera works the same from the image. The tool never sees or stores the password.

For your security, administrator access closes after **15 minutes without activity**. Activity means a click, a key press or scrolling; the page's own automatic checks don't count. It never closes while something is running, such as a build, copy, check, sync or resize, and the 15 minutes start again when the job finishes. If it does close, you'll see a 🔒 notice explaining that this is the only reason the password is asked for again: nothing else has happened and nothing was lost. Choose **Continue** and enter your password, and you carry on where you left off with your choices kept. An open image is closed safely and reopened in the same folder. In the terminal version the same notice appears at the question you left, and the question is asked again once your password is checked. If the password isn't given, the tool stops without changing anything.

> **Privacy:** the image carries every setting from your Batocera drive, including Wi-Fi passwords, logins for services like RetroAchievements and ScreenScraper, network and server settings, SSH keys and paired Bluetooth devices. Anyone who gets hold of the drive may be able to read them. If you don't want them in the image, start Batocera from your drive and remove them first. The tool shows this warning once, before reading your drive, and you must accept it to continue.

## Starting it

Double-click `batocera_to_img.py` (on GNOME, right-click it and choose **Run as a Program**), or run:

```
python3 batocera_to_img.py
```

It opens in your web browser. If you started it from a terminal, leave that terminal open while you use it.

You can also start it by double-clicking the file, on desktops that run scripts this way (such as KDE Plasma). Make it executable once first: right-click it, choose **Properties**, then **Permissions**, and tick **Is executable** (the wording varies by desktop). Or run `chmod +x batocera_to_img.py`. If your file manager asks whether to run the file or open it as text, choose **Run** or **Execute**. A file downloaded with a web browser is never executable to start with, even when it's executable on GitHub, so this step is needed after every download.

To use it in a terminal instead:

```
python3 batocera_to_img.py --terminal
```

The welcome page (and the end of a build) offers to add it to your app menu, so next time it's one click away.

## Building an image

Plug in your Batocera drive, start the tool and choose **Build a new image**. The steps are:

1. **Check:** makes sure the disk tools it needs are installed.
2. **Drive:** finds your Batocera drive automatically. If it can't, you can point it at the BATOCERA and SHARE locations yourself. When you continue, you'll see the privacy warning, then your password is asked for.
3. **Systems:** untick the systems you don't want. Everything outside the `roms` folder (saves, BIOS files, settings) is always included. An included system's whole folder is copied, plus any artwork its `gamelist.xml` points to outside that folder. **Choose games…** on a system lets you pick single games from it instead of the whole system. Each picked game's artwork, videos and manuals are found from the system's `gamelist.xml`, in whatever folders it points to. Anything else you want from that system can be added on the Files step.
4. **Extras:** bring along your favourites, games in your collections and games you have saves for, from systems you left out. Collections are trimmed so they only list games that are in the image.
5. **Files:** optional. Browse everything on the drive and see what goes in. Tick or untick anything, search all folders, or add files and folders from your computer. Ticking a box keeps the page where it is.
6. **Free space:** choose where to save the image, and how much free space to build in. It suggests your Ventoy drive if it's plugged in, otherwise a `Ventoy` folder in your home folder (created when the image is built). If you plug the Ventoy drive in while on this step, it appears at the top of the list. If there isn't enough space, the message lists what would help: less free space, another location, or freeing space on the drive (for example by deleting files you no longer need). The page notices freed space by itself, or press **🔄 Refresh**. In the terminal version, free the space and enter the amount again. The recommended amount is worked out for you (see the tips below).

   **Replacing an image with the same name:** if the file already exists, tick **Replace it** to overwrite it. Its space then counts as free, because it's replaced. If the new image only fits because of that, the page says so, and if you later untick **Replace it** or change the name or folder, it tells you there isn't enough space and that the earlier fit came from replacing the old image. The **Replace it** box also says what happens to the old image. Building directly on the drive deletes it when the build starts. Building on this computer first keeps it until the new image is completely copied, if there's room for both. If there isn't, it's deleted just before the copy, when your new image is already complete on your computer, so a failed copy can still be tried again.
   Saving to a USB or Ventoy drive? You can choose to **build on this computer, then copy it to the drive** (recommended: much quicker, and the drive is only written to once the image is complete) or **build directly on the drive** (no space needed on this computer). If the copy to the drive fails or you stop it, nothing unfinished is left on the drive and the finished image stays on this computer, with buttons to try again, keep it or delete it. Any image still waiting on this computer is shown on the welcome page next time.
7. **Build:** check the summary, choose whether to **check the copy afterwards**, then build. The progress bar shows the speed and how many files are done. You can cancel at any time.

If anything on your drive can't be read (a broken `gamelist.xml`, say), the Build step tells you before you start.

**When it's done** you get a summary:

- **Green** means everything went as expected.
- **Orange or red** means the image was built, but something needs a look: a file that couldn't be read, a game list that couldn't be used, a copy-check mismatch. Everything else was copied. Expand the list to see each problem; you can fix them on your Batocera drive and build again, or add what's missing by editing the image.
- **What went into the image** lists everything you chose, so you can review it.
- **Save report…** saves all of it as a text file.
- **Check the copy now** appears if you left the copy check unticked. Keep your Batocera drive plugged in for it.

A running image size is shown at the top of the Systems, Extras and Files steps. If you've built from this drive before, the tool offers to reuse your choices from last time.

## Booting it

1. If you didn't save it there directly, copy the `.img` file onto your Ventoy drive.
2. **Unplug your original Batocera drive** before booting the image. Both have the same partition names, and Batocera could use the wrong one.
3. Boot your Ventoy drive and choose the image.
4. Make a save, reboot, and check the save is still there.

On some setups the first Batocera splash screen may look low-res (for example when started from Ventoy, or on PCs that boot in legacy BIOS mode). This is only cosmetic: from the boot video onwards Batocera uses its own drivers, and nothing else is affected.

Keep your original drive until you're happy the image works.

## Editing an image

Choose **Edit an existing image** on the welcome page and pick your image. Editing works with full administrator rights, so you can open any image (even one made on another account), and add or copy out any files.

When an image opens, a short reminder notes that it holds your Batocera settings, such as saved Wi-Fi passwords, service logins and paired devices. To remove them from the image, boot it in Batocera and forget Wi-Fi networks, log out of services and unpair devices there; the changes are saved in the image. Images on a Ventoy drive, in your home folder, its `Ventoy` folder, Downloads and Desktop are listed; **Browse…** finds others. Close the image in the tool before booting, copying or moving it.

| To… | Do this |
|---|---|
| Add games or files | Open the folder (for example `roms/snes`) and use **Add files…** or **Add folder…** |
| Copy things to your computer | Tick them and choose **Copy to my computer…** |
| Remove things | Tick them and choose **Delete…** |
| Keep a copy of your saves | **Back up saves…** makes a zip of the image's saves on your computer and checks it opens |
| Get the same progress on both | **Sync saves…** copies the newest version of each save between the image and your Batocera drive |
| Make room or give space back | **Resize image…** sets how much free space the image has |

Your saves are protected throughout:

- **Backups:** a backup is offered before shrinking an image or deleting saves, and a backup never replaces an earlier one.
- **Sync:** it shows exactly what will change first, and never deletes anything. Every save it replaces is kept in your backup folder (`Batocera save backups` in your home folder, unless you choose another).

**Image on a USB stick?** Small jobs are fine where it is. For big ones (shrinking, growing a lot, adding thousands of small files) it's much quicker to copy the image to your computer yourself, open the copy with this tool, then copy it back.

## Tips

- **How much free space?** The recommendation covers working room, room for your saves and screenshots to grow, room to update Batocera from inside the image, and extra for systems with big saves (such as PS2 or Switch). If you plan to download artwork or themes, or add games from inside Batocera, add more. You can always change it later with **Resize image**.
- **Arcade games** (MAME, FinalBurn Neo and similar) can depend on other files, such as a parent game or a BIOS file. The tool adds the BIOS files it finds beside the game, but split or merged ROM sets may need extra files. Hover over the ⚠ arcade flag for details, and test those games after booting.
- **Check the copy** reads every file back and compares it with your drive. It catches faulty USB sticks, ports or cables, but takes about as long again as the copy.

## Troubleshooting

| Problem | What to do |
|---|---|
| A "SHARE" or unknown drive appears in your desktop's device list (such as Plasma's Disks & Devices) while building or editing | That's the image's SHARE partition, attached as a temporary virtual device so it can be formatted and filled. It exists only inside the image file, and nothing changes on your real drives. The tool asks your desktop to hide it. If your desktop still shows it, leave it alone and it disappears when the build finishes or the image is closed. |
| "The drive … isn't connected" on the Free space step | You typed or picked a folder on a drive that isn't plugged in. Plug it in and the page picks it up by itself, or choose another location. Any other folder that doesn't exist yet is simply created when the image is built. |
| No Batocera drive found | Plug it in and choose **Scan again**, or **Choose locations myself** and pick the mounted BATOCERA and SHARE locations. |
| "That drive is FAT32" | Save the image to another drive. FAT32 can't hold files over 4 GB. |
| The password prompt doesn't appear in the browser version | Your system may lack pkexec. Use `python3 batocera_to_img.py --terminal`. |
| "That image is already in use" | Close it wherever it's open (another window of this tool, or a disk utility), then try again. |
| The build seems slow at "Writing the SHARE partition's empty space into …img" | On exFAT drives (like Ventoy's) the image's empty space has to be written out; the progress bar shows it. Building on this computer first avoids most of the wait. |
| Batocera says it's out of space | Edit the image and use **Resize image** to add free space. |
| Saves don't stick after booting | Make sure the original Batocera drive was unplugged when you booted the image. |

For how everything works inside, see `TECHNICAL_REFERENCE.md`.
