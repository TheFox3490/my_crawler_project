## Repository navigation

# Moved ~/.local/share/steam. Ran steam. It deleted everything on system owned by user. #3671

## Description

Edit: Please stop posting stupid image memes or unhelpful messages. This interferes with Valve's ability to sift through the noise and see if anyone can figure out what triggers it.

This may not be a common problem because I change all sorts of configuration about my system. The script in question does something in a really, really stupid way, but it probably doesn't trigger the fail scenario for every system because...

Original Bug:

I am not sure what happened. I moved the folder in the title to a drive mounted under /media/user/BLAH and symlinked /home/user/.local/steam to the new location.

I launched steam. It did not launch, it offered to let me browse, and still could not find it when I pointed to the new location. Steam crashed. I restarted it.

It re-installed itself and everything looked great. Until I looked and saw that steam had apparently deleted everything owned by my user recursively from the root directory. Including my 3tb external drive I back everything up to that was mounted under /media.

Everything important, for the most part, was in the cloud. It is a huge hassle, but it is not a disaster. If there is the chance that moving your steam folder can result in recursively deleting *everything* in the directory tree you should probably just throw up an error instead of trying to point to other stuff. Or you know, allow the user to pick an install directory initially like on windows.

My system is ubuntu 14.04, and the drive I moved it to was ntfs if its worth anything.

## Activity

I am impressed how calm you stay about this. This is terrible. I just lost my home directory. All i did was start steam.sh with STEAM_DEBUG=1. I will investigate this and report back.

edit1: I suspect steam.sh got some bugs(does not check own variables) and when it tried to do scary things it crapped himself.

Line 468: rm -rf "$STEAMROOT/"*edit2: It gets better. Seems on windows Steam is overeager too! https://support.steampowered.com/kb_article.php?ref=9609-OBMP-2526 (The warning part is interesting. Because everybody reads this before uninstalling...)

Reacted by Aaron Franke, Matti Schneider, Parker Reed, jasonszhao, Alex O'leary, catsocks, Niklas, Diego Peixoto, ikbenlike, Alisa Sireneva and 18 moreReacted by vantroy, Matthis Kruse, Siarhei Krukau, Luke Nelson, Gaurav Kumar, Pieter Vantorre, Parker Reed, geeknik, Jeyfel Brandauer M, Daniel Aleksandersen and 41 moreReacted by Paul "Joey" Clark, Fanfan54 and Tommy VercetyReacted by xyang, Aleksandar Puharic, Jonas Stein, Kyrylo V. Polezhaiev and Safin SinghReacted by Harry Newsome, pizzanfruit, Paul, Torbjørn Viem Ness, Jonas Stein, Rakin Rahman and VasiliiGeneralovI agree, that line minimally requires an exists and not null check for $STEAMROOT

Reacted by Aaron Franke, Parker Reed, geeknik, Mice Pápai, imavlr, Sockie, Michael Accetto, swedneck, Arne Keller, Tommy Vercety and 1 more#scary!

As an ex programmer, that really makes me chuckle. Can I at least get an apology from whoever committed that comment without adding a fix?

Reacted by Mice Pápai, Oleg Prophet, Manfredi Giordano, red thing, pirocks, Biagio, Jabster28, Rakin Rahman, Dima Budiak, Daniel Pawłowski and 1 moreThis also happened to me a few weeks ago, my entire home was deleted by the steam.sh script.

introduced here Sep 10, 2013 https://github.com/indrora/steam_latest/commit/21cc14158c171f5912b04b83abf41205eb804b31 line 359

`rm -rf "$STEAMROOT/"*`

could be evaluated as`rm -rf "/"*`

if`$STEAMROOT`

is emptybut what exactly caused this? i've symlinked ~/.local/share/steam to, so i am a bit afraid to start steam :/

Reacted by Shaun Henderson, Barry Haertel, Agustín Covarrubias and Eddie Antonio SantosReacted by Andrew Vorobyov, Pharap, Catalin Gheonea, Deri Herdianto, Mijyuoon, Marvin Cai, Maor Kadosh, pito-svk, Joanna Adeele Siig, Umedzhon Abdumuminov and 13 moreReacted by Pranav Reddy MamidiReacted by Gerard Madorellpythoneer,

I believe the issue starts on line 19:

`# figure out the absolute path to the script being run a bit # non-obvious, the ${0%/*} pulls the path out of $0, cd's into the # specified directory, then uses $PWD to figure out where that # directory lives - and all this in a subshell, so we don't affect # $PWD STEAMROOT="$(cd "${0%/*}" && echo $PWD)" STEAMDATA="$STEAMROOT"`

This probably returns as empty which mean:

`rm -rf "$STEAMROOT/"*`

is the same ass`rm -rf "/"*`

.Reacted by J.M. Janzen, Felix Uhl, Parker Reed, Gerard Madorell, ikbenlike, Mikko Vedru, Giyas Umarov and Łukasz DrukałaReacted by Andy, vantroy, Parker Reed, hintss, Gerard Madorell, Pharap, Mijyuoon, Di, Stanislaw Halik, pito-svk and 27 moreReacted by Ruan, Alexander and SockieReacted by Gerard MadorellReacted by Mikko Vedru and Tommy VercetyReacted by Harry Newsome, Torbjørn Viem Ness, Mikko Vedru, Anderson Marques and Manuel MauteTcM1911,

that's my guess, too.

Yeah, they kinda need a readlink in there.

`STEAMROOT=$(readlink -nf "${0%/*}")`

@minio Not "only if".

`reset_steam`

is also invoked by removing your`.steam`

directory, since that sets`INITIAL_LAUNCH`

@minio A script accidentally running

`rm -rf /*`

is unacceptable in any scenario.Reacted by Matti Schneider, Isammoc, Jarek Samic, KyleDavidE, Mr. Metric, Stephen Underwood, Amelia Rozmus, geeknik, Stannaz, Robert and 106 moreit is like bumblebee all over again!

MrMEEE/bumblebee-Old-and-abbandoned#123Reacted by h1z1, xDShot, Sockie, QÍN Yuhào, Paul, Łukasz Drukała, Christos Papadopoulos and Eriec TanijayaReacted by ineeee, Adi Srini, Nathan Hollows, Fanfan54, Eriec Tanijaya, Rakin Rahman and Eugene MikhaylovI encountered Steam behaviour like with «--reset» for several times:

when I added «--reset» AND when I didn't. So — not «only if», can

confirm this, even having not deleted ~/.steam/ dir, too.Reacted by Eugene Mikhaylovwonder what the code path is to hit that rm without --reset

Can confirm; I have Steam bounded in an SELinux context ("Steam") and SELinux spits out:

`Context violation: process /home/indrora/.local/share/Steam/ubuntu12_32/steam is only allowed in context steam_context, attempted to remove /boot/efi/grub/efistub`

Ooops. I'll write a patch and PR it 🍺

### 248 remaining items

Load more actionsHas this problem been fixed? I really want to play the metro series, but this scares the crap out of me.

@craig-sanders Since you posted some cleaned-up code from the script and some good Bash scripting advice, a note: Always use the

`[[ ]]`

test syntax in Bash-specific scripts. It's safer and cleaner in all cases.- added a commit that references this issue
on Feb 19, 2019 Is this fixed? xD

whoa what the heck does the unassigned message mean

@aviwad It's just something GitHub does automatically when the assigned person doesn't actually do anything about the issue and someone comments on it again.

Its still happening. It deleted almost everything on my Ubuntu.

Hello @nicklleite, the investigation of the issue in this issue report concluded several years ago. Please open a new issue report.

?

- locked as resolved and limited conversation to collaborators
on Jun 2, 2021
