"""python -m newses"""
import warnings

warnings.filterwarnings("ignore", message="SOCKS support in urllib3")

from .ui.app import main  # noqa: E402

main()
