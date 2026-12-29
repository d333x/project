"""gost.gg linux checker x D3X. Entry point for the ZIP or the unpacked folder."""
from app import main

if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\nСеанс завершён.")
