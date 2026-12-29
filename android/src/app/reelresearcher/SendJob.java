package app.reelresearcher;

import android.app.job.JobParameters;
import android.app.job.JobService;

public final class SendJob extends JobService {
    @Override public boolean onStartJob(final JobParameters job) {
        new Thread(new Runnable() {
            @Override public void run() {
                new Outbox(SendJob.this).sendAll();
                jobFinished(job, false);
            }
        }).start();
        return true;
    }

    @Override public boolean onStopJob(JobParameters job) {
        return false;
    }
}
