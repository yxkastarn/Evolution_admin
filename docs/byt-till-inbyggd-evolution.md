# Byt från Flatpak-Evolution till Evolution från distributionen

Ett tillägg (plugin) som lägger menyn **Mejlassistent** i Evolution kan bara laddas av en Evolution
som är installerad med `apt`. Flatpak-versionen körs i en sandlåda och ser inte tillägg som
installeras på datorn.

Stegen nedan tar först två säkerhetskopior. Ingenting raderas: Flatpak-datan i
`~/.var/app/org.gnome.Evolution` ligger kvar tills du själv tar bort den.

## 0. Kontrollera vilken version apt har

```sh
lsb_release -ds
apt-cache policy evolution evolution-ews | grep -E '^[a-z]|Kandidat|Candidate'
```

Flatpak-versionen är 3.62. Har apt en äldre version (till exempel 3.52 i Ubuntu 24.04) fungerar
tillägget ändå, men att återställa en säkerhetskopia från 3.62 i en äldre version är inte testat.
Steg 6b (kopiera mapparna) är ett alternativ i så fall, och säkerhetskopiorna finns kvar om något
går fel.

## 1. Säkerhetskopia med Evolutions eget verktyg

I Flatpak-Evolution: **Arkiv → Säkerhetskopiera Evolution-data…** (på engelska *File → Back Up
Evolution Data…*). Spara filen i hemmappen, till exempel `~/evolution-backup.tar.gz`.

Den här filen innehåller konton, lokal e-post, kontakter, kalendrar och inställningar. Lösenord
finns inte med; Evolution frågar efter dem igen.

## 2. Stäng Evolution helt

```sh
flatpak kill org.gnome.Evolution 2>/dev/null; flatpak ps | grep -i evolution || echo "Evolution är stängd"
```

## 3. Egen kopia av allt Flatpak-data

```sh
tar czf ~/evolution-flatpak-full-$(date +%F).tar.gz -C ~ .var/app/org.gnome.Evolution
ls -lh ~/evolution-flatpak-full-*.tar.gz ~/evolution-backup.tar.gz
tar tzf ~/evolution-flatpak-full-$(date +%F).tar.gz | grep -c . 
```

Den sista raden visar hur många filer som kom med. Den ska vara större än 0. Fortsätt inte om
någon av filerna saknas.

## 4. Avinstallera Flatpak-Evolution (datan ligger kvar)

```sh
sudo flatpak uninstall org.gnome.Evolution
ls ~/.var/app/org.gnome.Evolution   # finns kvar
```

Använd **inte** `--delete-data`. Utan den flaggan tar Flatpak bort programmet men inte din data.

## 5. Installera Evolution med apt

```sh
sudo apt update
sudo apt install evolution evolution-ews
```

`evolution-ews` behövs för Microsoft 365-kontot (pocdev.se).

## 6a. Återställ säkerhetskopian (rekommenderat)

Kontrollera först att den nya Evolution inte redan har egna mappar:

```sh
ls -d ~/.config/evolution ~/.local/share/evolution 2>&1
```

Starta sedan Evolution. Första gången visas en guide där du kan välja **Återställ från
säkerhetskopia** och peka ut `~/evolution-backup.tar.gz`. Om guiden inte visas: **Arkiv →
Återskapa Evolution-data…** (*File → Restore Evolution Data…*). Verktyget byter namn på eventuella
befintliga mappar till `evolution_old` i stället för att skriva över dem.

## 6b. Alternativ: kopiera mapparna

Gör bara detta om steg 6a inte fungerade, och bara om kommandot i 6a visade att mapparna inte
finns. Evolution ska vara stängd.

```sh
test -e ~/.config/evolution || cp -a ~/.var/app/org.gnome.Evolution/config/evolution ~/.config/
test -e ~/.local/share/evolution || cp -a ~/.var/app/org.gnome.Evolution/data/evolution ~/.local/share/
```

`test -e … ||` gör att ingenting skrivs över om mappen redan finns. Utseendeinställningar (sparade
i Flatpakens egna GSettings) följer inte med på det här sättet.

## 7. Logga in i kontona igen

Lösenord och Microsoft-inloggning låg i Flatpakens egen nyckelring. Starta Evolution och skriv
lösenordet när det frågar. För pocdev.se öppnas Microsofts inloggning.

## 8. Mejlassistenten

Kontona behåller samma id, så `~/.config/evolution-mcp/config.toml` fungerar som förut.
Mejlassistenten använder automatiskt den inbyggda Evolution när `~/.config/evolution/sources`
finns. Om du själv har skrivit `evolution_config_dir = ".../.var/app/..."` i konfigfilen, ta bort
den raden.

```sh
cd ~/Evolution_admin            # där du klonade repot
git pull
uv tool install --reinstall .
evolution-mcp check
```

## 9. Bygg och installera tillägget

```sh
sudo apt install evolution-dev libebook1.2-dev libecal2.0-dev meson ninja-build gcc
cd ~/Evolution_admin
meson setup build evolution-plugin
ninja -C build
sudo ninja -C build install
```

Starta om Evolution. Menyn **Mejlassistent** finns i e-postvyn (i ☰-menyn uppe till höger). Den
har *Kör triage nu*, *Visa körningar*, *Välj AI…* och *Inställningar…*, som öppnas i ett fönster i
Evolution. Tillägget syns under **Redigera → Inställningar → Insticksmoduler** och kan stängas av där.

## När allt fungerar

Säkerhetskopiorna och `~/.var/app/org.gnome.Evolution` kan tas bort när du har kontrollerat att
all e-post, kontakter och kalendrar finns i den nya Evolution. Det behöver inte göras alls.
