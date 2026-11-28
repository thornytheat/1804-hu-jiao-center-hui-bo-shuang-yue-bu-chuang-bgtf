import argparse
import json
from pathlib import Path
from .workflow import Session,recall_DEFAULT_INPUT,recall_DEFAULT_CLOCK
from .profile import recall_BASE_CAPACITY
from .contact_log.service import recall_export_plan
from .retest_window.service import recall_trial_signature


def recall_main(arguments=None):
    recall_command = argparse.ArgumentParser(description='业务单据复演')
    recall_command.add_argument('--source',type=Path,default=recall_DEFAULT_INPUT)
    recall_command.add_argument('--clock',type=Path,default=recall_DEFAULT_CLOCK)
    recall_actions = recall_command.add_subparsers(dest='command',required=True)
    for name in ('evidence','rejections'):
        recall_actions.add_parser(name)
    for name in ('plan','compare','export','provisional'):
        recall_task = recall_actions.add_parser(name)
        recall_task.add_argument('--capacity',type=int,default=recall_BASE_CAPACITY)
        recall_task.add_argument('--unavailable',action='append',default=[])
        if name=='export':
            recall_task.add_argument('--mode',choices=('final','provisional'),default='final')
            recall_task.add_argument('destination',type=Path)
    recall_actions.add_parser('trial')
    recall_detail = recall_actions.add_parser('record')
    recall_detail.add_argument('reference')
    recall_config = recall_command.parse_args(arguments)
    try:
        session = Session(recall_config.source,recall_config.clock)
        if recall_config.command=='evidence':
            report=session.evidence()
        elif recall_config.command=='rejections':
            report=session.rejection_manifest()
        elif recall_config.command=='record':
            report=session.explain(recall_config.reference)
        elif recall_config.command=='plan':
            report=session.document(recall_config.capacity,recall_config.unavailable)
        elif recall_config.command=='provisional':
            report=session.provisional_document(recall_config.capacity,recall_config.unavailable)
            report['trial']=recall_trial_signature(session.provisional(recall_config.capacity,recall_config.unavailable)[1])
        elif recall_config.command=='trial':
            report=session.provisional_document()
            report['trial']=recall_trial_signature(session.provisional()[1])
            report={'trial':report['trial'],'summary':report['summary'],'totals':report['totals']}
        elif recall_config.command=='compare':
            report=session.difference(recall_config.capacity,recall_config.unavailable)
        else:
            if getattr(recall_config,'mode','final')=='provisional':
                key,plan,_=session.provisional(recall_config.capacity,recall_config.unavailable)
            else:
                key,plan,_=session.preview(recall_config.capacity,recall_config.unavailable)
            recall_export=recall_export_plan(plan,key)
            recall_config.destination.write_bytes(recall_export.contents)
            report={'sha256':recall_export.sha256,'rows':recall_export.row_count,'file':str(recall_config.destination)}
    except (ValueError,KeyError,OSError) as recall_error:
        recall_command.exit(2,f'{recall_error}\n')
    print(json.dumps(report,ensure_ascii=False,allow_nan=False,indent=2))

if __name__=='__main__':
    recall_main()
