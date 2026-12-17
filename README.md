# ChomikManager

Program w Pythonie 3 do zarzadzania, porzadkowania, masowego przenoszenia/kopiowania oraz indeksowania kolekcji plikow na **chomikuj.pl** (bez zewnetrznych bibliotek – dziala na czystej bibliotece standardowej Pythona 3.9+).

## Wykorzystane API (hybrydowe)

1. **Chomikuj Mobile API v3 (`https://mobile.chomikuj.pl/api/v3`)** – glowny, szybki interfejs JSON:
   - logowanie i informacje o koncie/transferze (rozmiary i transfer przeliczane poprawnie z KiB na bajty),
   - odczyt folderow (z automatyczna paginacja i odblokowywaniem folderow na haslo),
   - tworzenie i zmiana nazw folderow/plikow,
   - masowe przenoszenie plikow i folderow (`/api/v3/files/move`),
   - masowe usuwanie (`/api/v3/files/delete`),
   - wyszukiwanie, pobieranie i wysylanie plikow z wznawianiem (`partialUpload`).
2. **ChomikBox SOAP API (`https://box.chomikuj.pl/services/ChomikBoxService.svc`)** – logika ze starego skryptu (`chomikass2.py`) w Pythonie 3 (`Auth`, `Folders`, `AddFolder`, `RemoveFolder`, `Download`, `UploadToken`).
3. **Web Actions (`https://chomikuj.pl/action/...`)**:
   - pobieranie **daty dodania** plikow oraz **podsumowania folderu** (liczba plikow i rozmiar z podfolderami) z `/action/Files/FilesList`,
   - kopiowanie plikow do wskazanego folderu przez `CopyFileAction` (`FolderId` + `FolderTo`). Kopiowanie calych folderow tworzy strukture podfolderow i kopiuje kazdy plik pojedynczo po kolei.

---

## Uruchomienie

### 1. Tryb graficzny (GUI – Tkinter)
```bash
python chomik_app.py
```

Funkcje GUI:
- pasek **podsumowania biezacego folderu** (liczba podfolderow, plikow oraz rozmiar bezposredni i z podfolderami),
- sortowanie kolumn tabeli plikow (Nazwa, Typ, Rozmiar, Data dodania, ID),
- tworzenie, zmiana nazw, przenoszenie, kopiowanie zaznaczonych plikow oraz rekurencyjne kopiowanie folderu (plik po pliku z postepem na pasku statusu),
- **Uporzadkuj folder...**: porzadkowanie wg **kategorii**, **rozszerzenia**, **roku dodania** lub **przedzialow rozmiaru** (np. `0-50MB`, `51-100MB`, `101-200MB`, `201-300MB`, `301-400MB`, `401-1000MB`, `1000+MB`) z podgladem liczby plikow do posortowania w calosci,
- zakladka **Baza danych (SQLite) i Duplikaty**: skanowanie konta, **import listy plikow (CSV/JSON/TXT)**, wyszukiwanie offline, duplikaty, eksport CSV/JSON.

### 2. Interaktywna konsola (`shell`) i polecenia CLI

```bash
# Lista plikow i podsumowanie folderu
python chomik_app.py -l LOGIN ls "/Backup"

# Uporzadkowanie folderu wg wlasnych przedzialow rozmiaru (podglad i wykonanie)
python chomik_app.py -l LOGIN sort "/Backup" --mode size --ranges "0-50MB,51-100MB,101-200MB,201-300MB,301-400MB,401-1000MB,1000+MB"
python chomik_app.py -l LOGIN sort "/Backup" --mode size --ranges "0-50MB,51-100MB,101-200MB,201-300MB,301-400MB,401-1000MB,1000+MB" --apply

# Rekurencyjne kopiowanie calego folderu (plik po pliku)
python chomik_app.py -l LOGIN cpdir "/Wazne" "/Kopie" --new-name "Wazne_backup"

# Skanowanie do SQLite oraz import listy plikow (CSV / JSON / TXT)
python chomik_app.py -l LOGIN sync-db /
python chomik_app.py import-db lista_plikow.csv
python chomik_app.py db-search "faktura" --ext pdf
```

## Testy
```bash
python -m unittest discover -s tests -v
```

