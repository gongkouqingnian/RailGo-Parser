import argparse

from railgo.parser.entry import parseOnceMain


def main():
    parser = argparse.ArgumentParser(description="采集 RailGo 列车及车站数据")
    parser.add_argument("--planner", action="store_true", help="仅采集路线规划所需信息")
    args = parser.parse_args()
    parseOnceMain(planner=args.planner)


if __name__ == "__main__":
    main()
