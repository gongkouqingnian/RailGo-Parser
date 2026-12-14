from railgo.config import LOGGER, resetWorks
from railgo.parser.pipe import launchMainPipe


def parseOnceMain(planner=False):
    LOGGER.info("采集主进程启动")
    resetWorks()
    launchMainPipe(planner=planner)


if __name__ == "__main__":
    parseOnceMain()
