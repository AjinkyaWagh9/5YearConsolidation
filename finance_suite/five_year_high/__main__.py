"""python -m finance_suite.<app>  — launch the app standalone."""
import multiprocessing

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from .main import main
    main()
