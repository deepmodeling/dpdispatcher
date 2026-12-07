"""Implement the SDK-based Bohrium OpenAPI batch backend."""

import os
import shutil
import time
from typing import TYPE_CHECKING, Any
from zipfile import ZipFile

from dpdispatcher.utils.archive import safe_extract_zip
from dpdispatcher.utils.utils import customized_script_header_template

try:
    from bohrium import Bohrium
    from bohrium.resources import Job, Tiefblue
except ModuleNotFoundError:
    found_bohriumsdk = False
else:
    found_bohriumsdk = True

from dpdispatcher.dlog import dlog
from dpdispatcher.machine import Machine
from dpdispatcher.utils.job_status import JobStatus

if TYPE_CHECKING:
    from dpdispatcher.base_context import BaseContext
    from dpdispatcher.submission import Job as SubmissionJob
    from dpdispatcher.submission import Submission

shell_script_header_template = """
#!/bin/bash -l
"""


def unzip_file(zip_file: str, out_dir: str = "./") -> None:
    """Extract a ZIP archive into a local directory."""
    with ZipFile(zip_file, "r") as obj:
        safe_extract_zip(obj, out_dir)


class OpenAPI(Machine):
    """Submit and monitor jobs through the Bohrium SDK OpenAPI."""

    def __init__(self, context: "BaseContext", **kwargs: Any) -> None:  # noqa: ANN401
        super().__init__(context=context, **kwargs)
        if not found_bohriumsdk:
            raise ModuleNotFoundError(
                "bohriumsdk not installed. Install dpdispatcher with `pip install dpdispatcher[bohrium]`"
            )
        self.context = context
        self.remote_profile = context.remote_profile.copy()

        self.grouped = self.remote_profile.get("grouped", True)
        self.ignore_exit_code = context.remote_profile.get("ignore_exit_code", True)

        access_key = (
            self.remote_profile.get("access_key", None)
            or os.getenv("BOHRIUM_ACCESS_KEY", None)
            or os.getenv("ACCESS_KEY", None)
        )
        project_id = (
            self.remote_profile.get("project_id", None)
            or os.getenv("BOHRIUM_PROJECT_ID", None)
            or os.getenv("PROJECT_ID", None)
        )
        app_key = (
            self.remote_profile.get("app_key", None)
            or os.getenv("BOHRIUM_APP_KEY", None)
            or os.getenv("APP_KEY", None)
        )
        if access_key is None:
            raise ValueError(
                "remote_profile must contain 'access_key' or set environment variable 'BOHRIUM_ACCESS_KEY'"
            )
        if project_id is None:
            raise ValueError(
                "remote_profile must contain 'project_id' or set environment variable 'BOHRIUM_PROJECT_ID'"
            )
        self.client = Bohrium(
            access_key=access_key, project_id=project_id, app_key=app_key
        )
        self.storage = Tiefblue()
        self.job = Job(client=self.client)
        self.group_id = None

    def gen_script(self, job: "SubmissionJob") -> str:
        shell_script = super().gen_script(job)
        return shell_script

    def gen_script_header(self, job: "SubmissionJob") -> str:
        resources = job.resources
        if (
            resources["strategy"].get("customized_script_header_template_file")
            is not None
        ):
            shell_script_header = customized_script_header_template(
                resources["strategy"]["customized_script_header_template_file"],
                resources,
            )
        else:
            shell_script_header = shell_script_header_template
        return shell_script_header

    def gen_local_script(self, job: "SubmissionJob") -> str:
        script_str = self.gen_script(job)
        script_file_name = job.script_file_name
        self.context.write_local_file(fname=script_file_name, write_str=script_str)
        script_run_str = self.gen_script_command(job)
        script_run_file_name = f"{job.script_file_name}.run"
        self.context.write_local_file(
            fname=script_run_file_name, write_str=script_run_str
        )
        return script_file_name

    def _gen_backward_files_list(self, job: "SubmissionJob") -> list[str]:
        result_file_list = []
        # result_file_list.extend(job.backward_common_files)
        for task in job.job_task_list:
            result_file_list.extend(
                [os.path.join(task.task_work_path, b_f) for b_f in task.backward_files]
            )
        result_file_list.append(job.job_hash + "_last_err_file")
        result_file_list = list(set(result_file_list))
        return result_file_list

    def do_submit(self, job: "SubmissionJob") -> int:
        self.gen_local_script(job)

        project_id = self.remote_profile.get("project_id", 0)

        openapi_params = {
            "oss_path": job.upload_path,
            "input_file_type": 3,
            "input_file_method": 1,
            "job_type": "container",
            "job_name": self.remote_profile.get("job_name", "DP-GEN"),
            "project_id": project_id,
            "scass_type": self.remote_profile.get("machine_type", ""),
            "cmd": f"bash {job.script_file_name}",
            "out_files": self._gen_backward_files_list(job),
            "platform": self.remote_profile.get("platform", "ali"),
            "image_name": self.remote_profile.get("image_address", ""),
        }
        first_outlog = job.job_task_list[0].outlog
        if first_outlog is not None:
            openapi_params["log_files"] = os.path.join(
                job.job_task_list[0].task_work_path, first_outlog
            )
        if "real_user_id" in self.remote_profile:
            openapi_params["real_user_id"] = self.remote_profile["real_user_id"]
        if "session_id" in self.remote_profile:
            openapi_params["session_id"] = self.remote_profile["session_id"]
        openapi_params["job_id"] = job.job_id
        data = self.job.insert(**openapi_params)

        job.job_id = data.get("jobId", 0)
        # self.job_group_id = data.get("jobGroupId")
        job.job_state = JobStatus.waiting
        return job.job_id

    def _get_job_detail(self, job_id: int, group_id: int | None) -> dict[str, Any]:
        check_return = self.job.detail(job_id)
        assert check_return is not None, (
            f"Failed to retrieve tasks information. To resubmit this job, please "
            f"try again, if this problem still exists please delete the submission "
            f"file and try again.\nYou can check submission.submission_hash in the "
            f'previous log or type `grep -rl "{job_id}:job_group_id:{group_id}" '
            f"~/.dpdispatcher/dp_cloud_server/` to find corresponding file. "
            f"You can try with command:\n    "
            f'rm $(grep -rl "{job_id}:job_group_id:{group_id}" ~/.dpdispatcher/dp_cloud_server/)'
        )
        return check_return

    def check_status(self, job: "SubmissionJob") -> JobStatus:
        if job.job_id == "":
            return JobStatus.unsubmitted
        job_id = job.job_id
        group_id = None
        if hasattr(job, "jgid"):
            group_id = job.jgid
        numeric_job_id = int(job_id)
        numeric_group_id = int(group_id) if group_id is not None else None
        check_return = self._get_job_detail(numeric_job_id, numeric_group_id)
        try:
            dp_job_status = check_return["status"]
        except IndexError as e:
            dlog.error(
                f"cannot find job information in bohrium for job {job.job_id}. check_return:{check_return}; retry one more time after 60 seconds"
            )
            time.sleep(60)
            retry_return = self._get_job_detail(numeric_job_id, numeric_group_id)
            try:
                dp_job_status = retry_return["status"]
            except IndexError as e:
                raise RuntimeError(
                    f"cannot find job information in bohrium for job {job.job_id} {check_return} {retry_return}"
                )

        job_state = self.map_dp_job_state(
            dp_job_status,
            check_return.get("exitCode", 0),
            self.ignore_exit_code,
        )
        if job_state == JobStatus.finished:
            if self.remote_profile.get("output_log"):
                job_log = self.job.log(job_id)
                print(job_log, end="")
            self._download_job(job)
        elif self.remote_profile.get("output_log") and job_state == JobStatus.running:
            job_log = self.job.log(job_id)
            print(job_log, end="")
        return job_state

    def _download_job(self, job: "SubmissionJob") -> None:
        data = self.job.detail(job.job_id)
        job_url = data.get("resultUrl")
        if not job_url:
            return
        job_hash = job.job_hash
        result_filename = job_hash + "_back.zip"
        target_result_zip = os.path.join(self.context.local_root, result_filename)
        self.storage.download_from_url(job_url, target_result_zip)
        unzip_file(target_result_zip, out_dir=self.context.local_root)
        try:
            os.makedirs(os.path.join(self.context.local_root, "backup"), exist_ok=True)
            shutil.move(
                target_result_zip,
                os.path.join(
                    self.context.local_root,
                    "backup",
                    os.path.split(target_result_zip)[1],
                ),
            )
        except (OSError, shutil.Error) as e:
            dlog.exception("unable to backup file, " + str(e))

    def get_job_error(self, job: "SubmissionJob") -> str | None:
        """Retrieve diagnostics from the cloud result or job log."""
        try:
            self._download_job(job)
        except Exception as e:
            dlog.debug(f"Could not download result archive for job {job.job_hash}: {e}")
        error_path = os.path.join(
            self.context.local_root, job.job_hash + "_last_err_file"
        )
        if os.path.isfile(error_path):
            with open(error_path) as fp:
                return fp.read()
        try:
            return self.job.log(job.job_id)
        except Exception as e:
            dlog.debug(f"Could not retrieve cloud log for job {job.job_hash}: {e}")
            return None

    def check_finish_tag(self, job: "SubmissionJob") -> bool:
        job_tag_finished = job.job_hash + "_job_tag_finished"
        dlog.info("check if job finished: %s %s", job.job_id, job_tag_finished)
        return self.context.check_file_exists(job_tag_finished)
        # return
        # pass

    def check_if_recover(self, submission: "Submission") -> bool:
        return False
        # pass

    @staticmethod
    def map_dp_job_state(
        status: int | JobStatus,
        exit_code: int,
        ignore_exit_code: bool = True,
    ) -> JobStatus:
        if isinstance(status, JobStatus):
            return status
        map_dict = {
            -1: JobStatus.terminated,
            0: JobStatus.waiting,
            1: JobStatus.running,
            2: JobStatus.finished,
            3: JobStatus.waiting,
            4: JobStatus.running,
            5: JobStatus.terminated,
            6: JobStatus.running,
            9: JobStatus.waiting,
        }
        if status not in map_dict:
            dlog.error(f"unknown job status {status}")
            return JobStatus.unknown
        if status == -1 and ignore_exit_code:
            return JobStatus.finished
        return map_dict[status]

    def kill(self, job: "SubmissionJob") -> None:
        """Kill the job.

        Parameters
        ----------
        job : Job
            job
        """
        job_id = job.job_id
        self.job.kill(job_id)

    def get_exit_code(self, job: "SubmissionJob") -> int:
        """Get exit code of the job.

        Parameters
        ----------
        job : Job
            job

        Returns
        -------
        int
            exit code
        """
        check_return = self.job.detail(job.job_id)
        return check_return.get("exitCode", -999)
