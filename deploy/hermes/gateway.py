"""Run the installed Hermes gateway while retaining updates queued during migration."""
import sys

from hermes_cli.main import main
from telegram.ext import Updater
from telegram_commands import install_telegram_commands
from operation_identity import install as install_operation_identity


start_polling = Updater.start_polling


async def keep_queued_updates(self, *args, **kwargs):
    kwargs['drop_pending_updates'] = False
    return await start_polling(self, *args, **kwargs)


Updater.start_polling = keep_queued_updates
install_telegram_commands()
install_operation_identity()
sys.argv = ['hermes','gateway','run','--no-supervise','-v']
raise SystemExit(main())
