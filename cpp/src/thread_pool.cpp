#include "ninelives/thread_pool.hpp"

#include "ninelives/error.hpp"

namespace ninelives {

ThreadPool::ThreadPool(std::size_t blocks) {
    if (blocks == 0) {
        throw Error("a thread pool needs at least one thread");
    }
    threads_.reserve(blocks - 1);
    try {
        for (std::size_t block = 1; block < blocks; ++block) {
            threads_.emplace_back(&ThreadPool::work, this, block);
        }
    } catch (...) {
        stop();  // a thread the system refused must not leave the others running
        throw;
    }
}

ThreadPool::~ThreadPool() { stop(); }

void ThreadPool::stop() {
    {
        const std::lock_guard lock(mutex_);
        stopping_ = true;
    }
    start_.notify_all();
    for (std::thread& thread : threads_) {
        thread.join();
    }
    threads_.clear();
}

void ThreadPool::run(Task task, void* context) {
    {
        const std::lock_guard lock(mutex_);
        task_ = task;
        context_ = context;
        busy_ = threads_.size();
        ++round_;
    }
    start_.notify_all();
    task(context, 0);
    std::unique_lock lock(mutex_);
    finished_.wait(lock, [this] { return busy_ == 0; });
}

void ThreadPool::work(std::size_t block) {
    std::uint64_t done = 0;
    std::unique_lock lock(mutex_);
    while (true) {
        start_.wait(lock, [this, done] { return stopping_ || round_ != done; });
        if (stopping_) {
            return;
        }
        done = round_;
        const Task task = task_;
        void* const context = context_;
        lock.unlock();
        task(context, block);
        lock.lock();
        if (--busy_ == 0) {
            finished_.notify_one();
        }
    }
}

}  // namespace ninelives
