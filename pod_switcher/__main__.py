from pod_switcher.cli import parse_arguments
from pod_switcher.prepare import PodPreparationManager
from pod_switcher.podfile_parser import PodfileParser
from pod_switcher.cleanup import clean_cache, clean_cache_all
from pod_switcher.release_manager import run_release_worker
import pod_switcher.constant as constant

def execute_switch_process(args):
    podfile_parser = PodfileParser(args)
    prepare_manager = PodPreparationManager(args, podfile_parser)
    prepare_manager.prepare()

def main():
    args = parse_arguments()
    if getattr(args, "command", None) == "release-worker":
        constant.set_active_profile(args.profile)
        run_release_worker(args)
        return
    if getattr(args, "clean_cache_all", False):
        clean_cache_all(args._defaults_data)
        return
    if getattr(args, "clean_cache", False):
        constant.set_active_profile(args.profile)
        clean_cache(args.profile, args.profile_slug, args.config_path, args._defaults_data)
        return
    constant.set_active_profile(args.profile)
    execute_switch_process(args)
    

if __name__ == "__main__":
    main()
