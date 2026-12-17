"""Interfejs CLI oraz interaktywny shell do zarzadzania plikami na chomikuj.pl."""

import argparse
import getpass
import os
import shlex
import sys

from .client import ChomikManagerClient, normalize_path
from .database import ChomikDatabase, format_size
from .errors import ChomikError
from .organizer import DEFAULT_SIZE_RANGES, ChomikOrganizer


def _prompt_password(kind, identifier):
    return getpass.getpass(f"Podaj haslo ({kind}: {identifier}): ")


def _create_client(args):
    user = args.login or os.environ.get("CHOMIK_USER") or input("Login chomikuj.pl: ").strip()
    pwd = args.password or os.environ.get("CHOMIK_PASS") or getpass.getpass("Haslo: ")
    client = ChomikManagerClient(
        user,
        pwd,
        password_provider=_prompt_password,
        debug=getattr(args, "debug", False),
        debug_hook=lambda m: print(f"[DEBUG] {m}", file=sys.stderr),
    )
    client.login()
    return client


def _resolve_target_folder(client, path_or_id, create_missing=False):
    val = str(path_or_id).strip()
    if val.isdigit():
        return val
    return client.resolve_path(val, create_missing=create_missing)


def _print_listing(listing, path="/"):
    s = listing.summary or {}
    d_files = s.get("direct_files_count", len(listing.files))
    d_size = format_size(s.get("direct_files_bytes", sum(f.size_bytes for f in listing.files)))
    print(f"Folder: {path} (ID: {listing.folder_id})")
    line = f"Podsumowanie: bezposrednio {len(listing.folders)} podfolderow, {d_files} plikow ({d_size})"
    if s.get("tree_files_count") is not None:
        tree_sz = s.get("tree_size_text") or format_size(s.get("tree_size_bytes", 0))
        line += f" | caly folder z podfolderami: {s['tree_files_count']} plikow ({tree_sz})"
    print(line)
    print(f"Podfoldery ({len(listing.folders)}):")
    for f in listing.folders:
        lock = " [HASLO]" if f.has_password else ""
        print(f"  [DIR]  {f.name}{lock}  (id={f.folder_id})")
    print(f"Pliki ({len(listing.files)}):")
    for item in listing.files:
        print(f"  [FILE] {item.name}  ({format_size(item.size_bytes)}, id={item.file_id}, data={item.date or '-'})")


def _cmd_ls(args):
    client = _create_client(args)
    fid = _resolve_target_folder(client, args.path)
    listing = client.list_folder(fid, use_cache=False, include_web_meta=True)
    _print_listing(listing, args.path)


def _cmd_tree(args):
    client = _create_client(args)
    if args.soap:
        client.soap.auth()
        tree = client.get_folder_tree_soap("0")

        def show_soap(node, indent=0):
            print("  " * indent + f"- {node['name'] or '/'} (id={node['id']})")
            for ch in node.get("folders", []):
                show_soap(ch, indent + 1)

        show_soap(tree)
        return

    start_id = _resolve_target_folder(client, args.path)
    for fpath, fid, listing in client.walk(start_folder_id=start_id, start_path=args.path, include_web_meta=False):
        print(f"{fpath} (id={fid}, plikow={len(listing.files)}, folderow={len(listing.folders)})")


def _cmd_mkdir(args):
    client = _create_client(args)
    fid = client.mkdir(args.path)
    print(f"Utworzono/istnieje folder '{args.path}' -> ID: {fid}")


def _cmd_mv(args):
    client = _create_client(args)
    src_id = _resolve_target_folder(client, args.source)
    dst_id = _resolve_target_folder(client, args.target, create_missing=args.create_target)
    org = ChomikOrganizer(client)
    res = org.move_matching(
        src_id,
        dst_id,
        pattern=args.pattern,
        use_regex=args.regex,
        recursive=args.recursive,
        dry_run=not args.apply,
    )
    print(f"Dopasowano plikow: {len(res['matched'])}")
    for folder_label, item in res["matched"][:50]:
        print(f"  - [{folder_label}] {item.name} (id={item.file_id})")
    if len(res["matched"]) > 50:
        print(f"  ... i jeszcze {len(res['matched']) - 50} plikow.")
    if res["dry_run"]:
        print("TRYB PODGLADU (dry-run). Dodaj --apply, aby faktycznie przeniesc pliki.")
    else:
        print(f"Przeniesiono: {res['moved_count']} plikow.")


def _cmd_cp(args):
    client = _create_client(args)
    src_id = _resolve_target_folder(client, args.source)
    dst_id = _resolve_target_folder(client, args.target, create_missing=args.create_target)
    org = ChomikOrganizer(client)
    res = org.copy_matching(
        src_id,
        dst_id,
        pattern=args.pattern,
        use_regex=args.regex,
        dry_run=not args.apply,
        progress_callback=lambda done, tot, name: print(f"  [{done}/{tot}] Skopiowano: {name}"),
    )
    print(f"Dopasowano do skopiowania: {len(res['matched'])}")
    if res["dry_run"]:
        for item in res["matched"][:50]:
            print(f"  - {item.name} (id={item.file_id})")
        print("TRYB PODGLADU (dry-run). Dodaj --apply, aby skopiowac pliki pojedynczo.")
    else:
        print(f"Skopiowano: {res['copied_count']} plikow.")


def _cmd_cpdir(args):
    client = _create_client(args)
    src_id = _resolve_target_folder(client, args.source)
    dst_parent_id = _resolve_target_folder(client, args.target_parent, create_missing=True)
    print("Kopiowanie folderu: tworzenie podfolderow i kopiowanie plikow pojedynczo...")
    res = client.copy_folder_recursive(
        src_id,
        dst_parent_id,
        new_name=args.new_name,
        progress_callback=lambda done, tot, name, _did: print(f"  [{done}/{tot}] Skopiowano: {name}"),
    )
    print(f"Gotowe. Nowy folder ID={res['target_folder_id']}, utworzono folderow: {res['created_folders']}, skopiowano plikow: {res['copied_files']}/{res['total_files']}")


def _cmd_sort(args):
    client = _create_client(args)
    fid = _resolve_target_folder(client, args.path)
    org = ChomikOrganizer(client)
    res = org.sort_folder(fid, mode=args.mode, size_ranges=args.ranges, dry_run=not args.apply)
    print(f"Lacznie plikow do posortowania w calosci: {res['total_files']} ({format_size(res['total_bytes'])})")
    for grp in res["plan"]:
        status = f"istniejacy id={grp['existing_folder_id']}" if grp["existing_folder_id"] else "nowy folder"
        print(f"  -> {grp['target_folder_name']}: {grp['count']} plikow ({format_size(grp['total_bytes'])}, {status})")
    if res["dry_run"]:
        print("TRYB PODGLADU (dry-run). Dodaj --apply, aby wykonac porzadkowanie.")
    else:
        print(f"Posortowano i przeniesiono: {res['moved_files']} plikow.")


def _cmd_rename(args):
    client = _create_client(args)
    if args.folder:
        fid = _resolve_target_folder(client, args.target)
        client.rename_folder(fid, args.new_name)
        print(f"Zmieniono nazwe folderu ID={fid} na '{args.new_name}'.")
    else:
        client.rename_file(args.target, args.new_name)
        print(f"Zmieniono nazwe pliku ID={args.target} na '{args.new_name}'.")


def _cmd_rm(args):
    client = _create_client(args)
    if not args.yes:
        ans = input(f"Czy na pewno usunac pliki={args.files} foldery={args.folders}? [tak/N]: ").strip().lower()
        if ans not in ("tak", "t", "y", "yes"):
            print("Anulowano.")
            return
    client.delete_items(file_ids=args.files, folder_ids=args.folders)
    print("Usunieto wskazane elementy.")


def _cmd_upload(args):
    client = _create_client(args)
    fid = _resolve_target_folder(client, args.target, create_missing=True)
    if os.path.isdir(args.local_path):
        total = 0
        for root, _dirs, files in os.walk(args.local_path):
            rel = os.path.relpath(root, args.local_path)
            remote_sub = args.target if rel == "." else f"{args.target.rstrip('/')}/{rel.replace(os.sep, '/')}"
            sub_id = client.mkdir(remote_sub)
            for fname in sorted(files):
                fpath = os.path.join(root, fname)
                print(f"Wysylanie: {fpath} -> {remote_sub}")
                client.upload_file(fpath, sub_id, method=args.method)
                total += 1
        print(f"Wyslano plikow: {total}")
    else:
        print(f"Wysylanie: {args.local_path} -> folder ID={fid}")
        client.upload_file(args.local_path, fid, method=args.method)
        print("Wyslano pomyslnie.")


def _cmd_download(args):
    client = _create_client(args)
    out_path = args.output or f"file_{args.file_id}"
    saved = client.download_file(args.file_id, out_path)
    print(f"Pobrano do: {saved}")


def _cmd_sync_db(args):
    client = _create_client(args)
    db = ChomikDatabase(args.db)
    try:
        start_id = _resolve_target_folder(client, args.path)
        print(f"Skanowanie '{args.path}' do bazy {args.db}...")
        res = db.sync_from_client(
            client,
            start_folder_id=start_id,
            start_path=args.path,
            include_web_meta=not args.no_dates,
            progress_callback=lambda fp, _fid, cnt, df, tf: print(f"  [{df}] {fp} (+{cnt} plikow, razem {tf})"),
        )
        print(
            f"Zakonczono: foldery={res['folders_count']}, pliki={res['files_count']}, "
            f"rozmiar={format_size(res['total_bytes'])}"
        )
    finally:
        db.close()


def _cmd_import_db(args):
    db = ChomikDatabase(args.db)
    try:
        res = db.import_file_list(args.input_file, replace_existing=args.replace)
        print(
            f"Zaimportowano z '{res['source']}': foldery={res['folders_count']}, "
            f"pliki={res['files_count']}, rozmiar={format_size(res['total_bytes'])}"
        )
    finally:
        db.close()


def _cmd_db_search(args):
    db = ChomikDatabase(args.db)
    try:
        rows = db.search(
            query=args.query,
            extension=args.ext,
            folder_prefix=args.folder,
            limit=args.limit,
        )
        print(f"Znaleziono w bazie: {len(rows)}")
        for r in rows:
            print(f"  [{r['file_id']}] {r['full_path']} ({format_size(r['size_bytes'])}, data={r['uploaded_at'] or '-'})")
    finally:
        db.close()


def _cmd_duplicates(args):
    db = ChomikDatabase(args.db)
    try:
        groups = db.find_duplicates(by=args.by)
        total_wasted = sum(g["wasted_bytes"] for g in groups)
        print(f"Grup duplikatow: {len(groups)}, mozliwe do odzyskania: {format_size(total_wasted)}")
        for g in groups[:50]:
            print(f"\n* {g['name']} ({format_size(g['size_bytes'])}) x{g['count']}")
            for item in g["items"]:
                print(f"    - id={item['file_id']}  {item['full_path']}")
        if args.cleanup:
            client = _create_client(args)
            org = ChomikOrganizer(client)
            res = org.cleanup_duplicates(
                db,
                strategy=args.strategy,
                action=args.cleanup,
                trash_path=args.trash_path,
                dry_run=not args.apply,
            )
            print(f"\nKandydatow do czyszczenia: {len(res['candidates'])}")
            if res["dry_run"]:
                print("TRYB PODGLADU (dry-run). Dodaj --apply, aby wykonac.")
            else:
                print(f"Przetworzono duplikatow: {res['processed_count']}")
    finally:
        db.close()


def _cmd_stats(args):
    db = ChomikDatabase(args.db)
    try:
        st = db.get_stats()
        print(f"Foldery: {st['folders_count']}")
        print(f"Pliki:   {st['files_count']}")
        print(f"Rozmiar: {format_size(st['total_bytes'])}")
        print("\nTop rozszerzenia:")
        for row in st["by_extension"][:15]:
            print(f"  {row['ext']:<10} {row['files_count']:>6} plikow   {format_size(row['total_bytes'])}")
        print("\nNajwieksze foldery:")
        for row in st["largest_folders"][:15]:
            print(f"  {row['folder_path']} ({row['files_count']} plikow, {format_size(row['total_bytes'])})")
    finally:
        db.close()


def _cmd_export(args):
    db = ChomikDatabase(args.db)
    try:
        if args.format == "json":
            cnt = db.export_json(args.output)
        else:
            cnt = db.export_csv(args.output)
        print(f"Wyeksportowano {cnt} rekordow do {args.output}")
    finally:
        db.close()


def _cmd_shell(args):
    client = _create_client(args)
    cwd_path = "/"
    cwd_id = "0"
    db_path = args.db

    print("Interaktywna powloka ChomikManager. Wpisz 'help' po liste komend.")
    while True:
        try:
            line = input(f"chomik:{cwd_path}> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue
        try:
            parts = shlex.split(line)
        except ValueError as exc:
            print(f"Blad skladni: {exc}")
            continue
        cmd, rest = parts[0].lower(), parts[1:]
        try:
            if cmd in ("exit", "quit", "q"):
                break
            if cmd == "help":
                print(
                    "Komendy:\n"
                    "  ls [sciezka]                  - wyswietl zawartosc i podsumowanie folderu\n"
                    "  cd <sciezka|/>                - zmien biezacy folder\n"
                    "  mkdir <nazwa|sciezka>         - utworz folder\n"
                    "  mv <wzorzec> <cel> [--apply]  - przenies pliki z biezacego folderu\n"
                    "  cp <wzorzec> <cel> [--apply]  - kopiuj pliki z biezacego folderu\n"
                    "  sort <category|ext|year|size> [--apply] - uporzadkuj biezacy folder\n"
                    "  rename <file_id> <nowa_nazwa> - zmien nazwe pliku\n"
                    "  rm-file <file_id>             - usun plik\n"
                    "  sync-db                       - zindeksuj konto do SQLite\n"
                    "  import <plik.csv|json|txt>    - importuj liste plikow do SQLite\n"
                    "  find <tekst>                  - szukaj w lokalnej bazie SQLite\n"
                    "  dups                          - pokaz duplikaty w bazie SQLite\n"
                    "  exit                          - wyjscie"
                )
            elif cmd == "ls":
                target = cwd_id if not rest else _resolve_target_folder(client, _join(cwd_path, rest[0]))
                _print_listing(client.list_folder(target, use_cache=False, include_web_meta=True), rest[0] if rest else cwd_path)
            elif cmd == "cd":
                target_path = "/" if not rest else _join(cwd_path, rest[0])
                cwd_id = client.resolve_path(target_path)
                cwd_path = target_path
            elif cmd == "mkdir" and rest:
                new_path = _join(cwd_path, rest[0])
                fid = client.mkdir(new_path)
                print(f"OK: {new_path} (id={fid})")
            elif cmd == "mv" and len(rest) >= 2:
                apply_flag = "--apply" in rest
                args_clean = [x for x in rest if x != "--apply"]
                dst_id = _resolve_target_folder(client, _join(cwd_path, args_clean[1]), create_missing=True)
                res = ChomikOrganizer(client).move_matching(cwd_id, dst_id, pattern=args_clean[0], dry_run=not apply_flag)
                print(f"Dopasowano: {len(res['matched'])}, przeniesiono: {res['moved_count']} (dry_run={res['dry_run']})")
            elif cmd == "cp" and len(rest) >= 2:
                apply_flag = "--apply" in rest
                args_clean = [x for x in rest if x != "--apply"]
                dst_id = _resolve_target_folder(client, _join(cwd_path, args_clean[1]), create_missing=True)
                res = ChomikOrganizer(client).copy_matching(cwd_id, dst_id, pattern=args_clean[0], dry_run=not apply_flag)
                print(f"Dopasowano: {len(res['matched'])}, skopiowano: {res['copied_count']} (dry_run={res['dry_run']})")
            elif cmd == "sort":
                apply_flag = "--apply" in rest
                mode = next((x for x in rest if x in ("category", "extension", "ext", "year", "size")), "category")
                if mode == "ext":
                    mode = "extension"
                res = ChomikOrganizer(client).sort_folder(cwd_id, mode=mode, dry_run=not apply_flag)
                print(f"Lacznie plikow do posortowania: {res['total_files']} ({format_size(res['total_bytes'])})")
                for g in res["plan"]:
                    print(f"  -> {g['target_folder_name']} ({g['count']} plikow, {format_size(g['total_bytes'])})")
                print(f"Przeniesiono: {res['moved_files']} (dry_run={res['dry_run']})")
            elif cmd == "rename" and len(rest) >= 2:
                client.rename_file(rest[0], rest[1], folder_id=cwd_id)
                print("Zmieniono nazwe.")
            elif cmd == "rm-file" and rest:
                client.delete_items(file_ids=rest, parent_folder_id=cwd_id)
                print("Usunieto.")
            elif cmd == "sync-db":
                db = ChomikDatabase(db_path)
                try:
                    res = db.sync_from_client(client)
                    print(f"Zapisano: {res['files_count']} plikow w {res['folders_count']} folderach.")
                finally:
                    db.close()
            elif cmd == "import" and rest:
                db = ChomikDatabase(db_path)
                try:
                    res = db.import_file_list(rest[0])
                    print(f"Zaimportowano: {res['files_count']} plikow ({format_size(res['total_bytes'])}).")
                finally:
                    db.close()
            elif cmd == "find" and rest:
                db = ChomikDatabase(db_path)
                try:
                    for r in db.search(query=" ".join(rest), limit=50):
                        print(f"  [{r['file_id']}] {r['full_path']} ({format_size(r['size_bytes'])}, data={r['uploaded_at'] or '-'})")
                finally:
                    db.close()
            elif cmd == "dups":
                db = ChomikDatabase(db_path)
                try:
                    groups = db.find_duplicates()
                    print(f"Grup duplikatow: {len(groups)}")
                    for g in groups[:20]:
                        print(f"  {g['name']} x{g['count']} ({format_size(g['size_bytes'])})")
                finally:
                    db.close()
            else:
                print("Nieznana komenda lub brak argumentow. Wpisz 'help'.")
        except ChomikError as exc:
            print(f"Blad: {exc}")


def _join(cwd, target):
    if target.startswith("/"):
        return normalize_path(target)
    return normalize_path(f"{cwd.rstrip('/')}/{target}")


def build_parser():
    parser = argparse.ArgumentParser(
        prog="chomik_app.py",
        description="ChomikManager - zarzadzanie, porzadkowanie i indeksowanie plikow na chomikuj.pl",
    )
    parser.add_argument("-l", "--login", help="Login chomikuj.pl (lub zmienna CHOMIK_USER)")
    parser.add_argument("-p", "--password", help="Haslo (lub zmienna CHOMIK_PASS)")
    parser.add_argument("--db", default="chomik_index.db", help="Sciezka do bazy SQLite (domyslnie chomik_index.db)")
    parser.add_argument("--debug", action="store_true", help="Logowanie zapytan API")

    sub = parser.add_subparsers(dest="command")

    sub.add_parser("gui", help="Uruchom okienkowy menedzer plikow (Tkinter)")
    sub.add_parser("shell", help="Uruchom interaktywna konsole")

    p_ls = sub.add_parser("ls", help="Wyswietl zawartosc i podsumowanie folderu")
    p_ls.add_argument("path", nargs="?", default="/", help="Sciezka lub ID folderu")

    p_tree = sub.add_parser("tree", help="Wyswietl drzewo folderow")
    p_tree.add_argument("path", nargs="?", default="/", help="Sciezka startowa")
    p_tree.add_argument("--soap", action="store_true", help="Pobierz drzewo szybkim zapytaniem SOAP")

    p_mkdir = sub.add_parser("mkdir", help="Utworz folder (rekurencyjnie)")
    p_mkdir.add_argument("path", help="Sciezka nowego folderu")

    p_mv = sub.add_parser("mv", help="Przenies pliki pasujace do wzorca")
    p_mv.add_argument("source", help="Folder zrodlowy (sciezka lub ID)")
    p_mv.add_argument("target", help="Folder docelowy (sciezka lub ID)")
    p_mv.add_argument("--pattern", default="*", help="Wzorzec nazwy (domyslnie '*')")
    p_mv.add_argument("--regex", action="store_true", help="Traktuj --pattern jako wyrazenie regularne")
    p_mv.add_argument("--recursive", action="store_true", help="Przeszukaj podfoldery")
    p_mv.add_argument("--create-target", action="store_true", help="Utworz folder docelowy jesli nie istnieje")
    p_mv.add_argument("--apply", action="store_true", help="Wykonaj faktycznie (bez tego tylko podglad dry-run)")

    p_cp = sub.add_parser("cp", help="Kopiuj pliki pasujace do wzorca")
    p_cp.add_argument("source", help="Folder zrodlowy")
    p_cp.add_argument("target", help="Folder docelowy")
    p_cp.add_argument("--pattern", default="*", help="Wzorzec nazwy")
    p_cp.add_argument("--regex", action="store_true", help="Traktuj --pattern jako regex")
    p_cp.add_argument("--create-target", action="store_true", help="Utworz folder docelowy")
    p_cp.add_argument("--apply", action="store_true", help="Wykonaj faktycznie")

    p_cpdir = sub.add_parser("cpdir", help="Skopiuj caly folder rekurencyjnie (plik po pliku)")
    p_cpdir.add_argument("source", help="Folder zrodlowy (sciezka lub ID)")
    p_cpdir.add_argument("target_parent", help="Folder nadrzedny docelowy")
    p_cpdir.add_argument("--new-name", help="Opcjonalna nowa nazwa kopii")

    p_sort = sub.add_parser("sort", help="Uporzadkuj folder do podfolderow")
    p_sort.add_argument("path", help="Sciezka lub ID folderu")
    p_sort.add_argument("--mode", choices=["category", "extension", "year", "size"], default="category")
    p_sort.add_argument(
        "--ranges",
        default=",".join(DEFAULT_SIZE_RANGES),
        help="Przedzialy dla --mode size, np. '0-50MB,51-100MB,101-200MB,401-1000MB,1000+MB'",
    )
    p_sort.add_argument("--apply", action="store_true", help="Wykonaj faktycznie")

    p_ren = sub.add_parser("rename", help="Zmien nazwe pliku lub folderu")
    p_ren.add_argument("target", help="ID pliku (lub sciezka/ID folderu przy --folder)")
    p_ren.add_argument("new_name", help="Nowa nazwa")
    p_ren.add_argument("--folder", action="store_true", help="Zmien nazwe folderu zamiast pliku")

    p_rm = sub.add_parser("rm", help="Usun pliki i/lub foldery po ID")
    p_rm.add_argument("--files", nargs="*", default=[], help="Lista ID plikow")
    p_rm.add_argument("--folders", nargs="*", default=[], help="Lista ID folderow")
    p_rm.add_argument("-y", "--yes", action="store_true", help="Pomin potwierdzenie")

    p_up = sub.add_parser("upload", help="Wyslij plik lub caly folder na chomika")
    p_up.add_argument("local_path", help="Plik lub katalog lokalny")
    p_up.add_argument("target", help="Docelowa sciezka lub ID folderu na chomiku")
    p_up.add_argument("--method", choices=["auto", "mobile", "soap"], default="auto")

    p_dl = sub.add_parser("download", help="Pobierz plik po ID")
    p_dl.add_argument("file_id", help="ID pliku")
    p_dl.add_argument("-o", "--output", help="Sciezka zapisu")

    p_sync = sub.add_parser("sync-db", help="Zindeksuj cale konto lub folder do lokalnej bazy SQLite")
    p_sync.add_argument("path", nargs="?", default="/", help="Sciezka startowa")
    p_sync.add_argument("--no-dates", action="store_true", help="Pomin pobieranie dat z WWW (szybsze)")

    p_imp = sub.add_parser("import-db", help="Zaimportuj liste plikow (CSV/JSON/TXT) do bazy SQLite")
    p_imp.add_argument("input_file", help="Sciezka pliku CSV, JSON lub TXT")
    p_imp.add_argument("--replace", action="store_true", help="Zastap cala obecna zawartosc bazy")

    p_dbs = sub.add_parser("db-search", help="Przeszukaj lokalna baze SQLite (offline)")
    p_dbs.add_argument("query", nargs="?", help="Szukany tekst")
    p_dbs.add_argument("--ext", help="Filtruj po rozszerzeniu (np. pdf)")
    p_dbs.add_argument("--folder", help="Filtruj po prefiksie sciezki")
    p_dbs.add_argument("--limit", type=int, default=100)

    p_dup = sub.add_parser("duplicates", help="Znajdz i opcjonalnie posprzataj duplikaty z bazy SQLite")
    p_dup.add_argument("--by", choices=["name_size", "name"], default="name_size")
    p_dup.add_argument("--cleanup", choices=["move", "delete"], help="Przenies do kosza lub usun")
    p_dup.add_argument("--strategy", choices=["keep_shortest_path", "keep_oldest"], default="keep_shortest_path")
    p_dup.add_argument("--trash-path", default="/_Duplikaty")
    p_dup.add_argument("--apply", action="store_true", help="Wykonaj czyszczenie (inaczej podglad)")

    sub.add_parser("stats", help="Pokaz statystyki zindeksowanej kolekcji")

    p_exp = sub.add_parser("export", help="Eksportuj baze SQLite do CSV lub JSON")
    p_exp.add_argument("output", help="Sciezka pliku wyjsciowego")
    p_exp.add_argument("--format", choices=["csv", "json"], default="csv")

    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command in (None, "gui"):
        from .gui import launch_gui

        launch_gui(db_path=args.db, initial_user=args.login or "")
        return 0

    handlers = {
        "shell": _cmd_shell,
        "ls": _cmd_ls,
        "tree": _cmd_tree,
        "mkdir": _cmd_mkdir,
        "mv": _cmd_mv,
        "cp": _cmd_cp,
        "cpdir": _cmd_cpdir,
        "sort": _cmd_sort,
        "rename": _cmd_rename,
        "rm": _cmd_rm,
        "upload": _cmd_upload,
        "download": _cmd_download,
        "sync-db": _cmd_sync_db,
        "import-db": _cmd_import_db,
        "db-search": _cmd_db_search,
        "duplicates": _cmd_duplicates,
        "stats": _cmd_stats,
        "export": _cmd_export,
    }
    try:
        handlers[args.command](args)
        return 0
    except ChomikError as exc:
        print(f"Blad: {exc}", file=sys.stderr)
        return 1
