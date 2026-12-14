"""Console entry point for the packaged loopback Web server."""
import multiprocessing

if __name__ == '__main__':
    multiprocessing.freeze_support()
    from web.server import main
    main()
