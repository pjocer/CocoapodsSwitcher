from colorama import Fore, Style

def log(msg: str, color = None):
    if color:
        print(f"{color}[INFO] {msg}{Style.RESET_ALL}")
    else:
        print(f"[INFO] {msg}")

def warn(msg: str):
    print(f"{Fore.YELLOW}[WARN] {msg}{Style.RESET_ALL}")

def error(msg: str):
    print(f"{Fore.RED}[ERROR] {msg}{Style.RESET_ALL}")