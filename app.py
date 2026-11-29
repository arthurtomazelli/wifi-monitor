"""Monitor de Wi-Fi da casa.

    python app.py --modo notebook [--auto | --dry-run] [--servidor IP:porta]
    python app.py --modo hotspot
    python app.py --modo notebook --perf
"""

import argparse
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))

from wifimon import config as configuration  # noqa: E402


def server_address(text):
    host, sep, port = text.rpartition(":")
    if not sep or not host or not port.isdigit() or not 0 < int(port) < 65536:
        raise argparse.ArgumentTypeError("use IP:porta, ex.: 192.168.1.100:8765")
    return f"{host}:{int(port)}"


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Monitor de Wi-Fi da casa.")
    parser.add_argument("--modo", choices=["notebook", "hotspot"])
    parser.add_argument("--auto", action="store_true",
                        help="(notebook) troca de rede automaticamente")
    parser.add_argument("--dry-run", action="store_true",
                        help="(notebook) mostra o que faria, sem trocar")
    parser.add_argument("--servidor", type=server_address, metavar="IP:PORTA",
                        help="(notebook) envia as leituras ao PC do hotspot")
    parser.add_argument("--perf", action="store_true",
                        help="mede CPU e memória do próprio programa")
    parser.add_argument("--perf-segundos", type=int, default=60, metavar="N",
                        help="duração de cada fase do --perf (padrão 60)")
    parser.add_argument("--atualizar-fabricantes", action="store_true",
                        help="baixa do IEEE a lista de fabricantes por MAC")
    parser.add_argument("--config", type=Path, default=APP_DIR / "config.json")
    args = parser.parse_args(argv)
    if not args.modo and not args.atualizar_fabricantes:
        parser.error("informe --modo notebook ou --modo hotspot")
    if args.perf_segundos < 5:
        parser.error("--perf-segundos deve ser pelo menos 5")
    return args


def main(argv=None):
    args = parse_args(argv)
    if sys.platform != "win32":
        print("Este programa só roda no Windows.", file=sys.stderr)
        return 2
    try:
        config = configuration.load(args.config)
    except configuration.ConfigError as error:
        print(f"Erro na configuração: {error}", file=sys.stderr)
        return 2

    data_dir = APP_DIR / "logs"
    if args.atualizar_fabricantes:
        from wifimon import vendors
        try:
            count = vendors.download(data_dir / "oui.csv")
        except (OSError, ValueError) as error:
            print(f"Não consegui baixar: {error}", file=sys.stderr)
            return 1
        print(f"{count} prefixos salvos em {data_dir / 'oui.csv'}")
        return 0

    from wifimon import ui, winsys
    try:
        winsys.lower_priority()
    except Exception as error:  # prioridade é só otimização
        print(f"Aviso: não baixei a prioridade: {error}", file=sys.stderr)

    restore = ui.setup_console()
    try:
        if args.perf:
            from wifimon import perf
            perf.run(args.modo, config, data_dir, args.perf_segundos)
        elif args.modo == "notebook":
            from wifimon import notebook
            notebook.run(config, data_dir, args.auto, args.dry_run, args.servidor)
        else:
            from wifimon import hostmode
            hostmode.run(config, data_dir)
    except KeyboardInterrupt:
        pass
    finally:
        restore()
    return 0


if __name__ == "__main__":
    sys.exit(main())
